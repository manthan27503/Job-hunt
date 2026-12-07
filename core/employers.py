"""Priority employer list and the feed rotation that uses it.

The list is data/employers/priority_employers.csv, built from researched
records by tools/build_priority_list.py. It does three things in a run:

1. Rotation. Employers whose public job feed (Workday, Greenhouse, Lever,
   Ashby, SmartRecruiters) was verified are added to the collectors on the
   schedule set in the list ("Check every (days)", currently 1 for all, so
   every feed is searched every day). Boards in .env are always searched.
2. Labels. The report shows a job's employer rank next to it. The rank is
   about the employer and never changes the job's own match score, its
   verification or whether it is recommended.
3. Discovery. Employers seen in a run that are not on the list are written
   to data/employers/discovered_employers.csv, so the list keeps growing
   instead of becoming the only place vacancies come from.

A second, wider list sits beside it: data/employers/reference_companies.csv,
built from the job-market spreadsheets you supplied (tools/build_reference_list.py).
It holds thousands of companies seen hiring for analyst-type roles in India.
Those with a confirmed public job feed are searched every day like the
priority list; the rest are used to recognise their jobs in the report.

A missing or broken list file never stops a run: rotation and labels are
simply skipped.
"""

from __future__ import annotations

import csv
import re
import zlib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

FEED_KINDS = ("workday", "greenhouse", "lever", "ashby", "smartrecruiters")
# Read by collectors/other_systems.py; kept in step with core.portals.OTHER_KINDS.
OTHER_FEED_KINDS = ("oracle", "successfactors", "phenom", "icims", "zoho", "keka", "workable", "bamboohr",
                    "breezy", "jobvite", "teamtailor", "freshteam")
SETTINGS_FIELD = {
    "workday": "workday_boards", "greenhouse": "greenhouse_boards", "lever": "lever_boards",
    "ashby": "ashby_boards", "smartrecruiters": "smartrecruiters_boards",
    **{k: "other_feeds" for k in OTHER_FEED_KINDS},
}
COLLECTOR_FOR = {**{k: k for k in FEED_KINDS}, **{k: "other_systems" for k in OTHER_FEED_KINDS}}
DISCOVERED_FIELDS = ["company", "first_seen", "last_seen", "listings", "sources", "sample_role", "sample_location"]

_SUFFIX = re.compile(
    r"\b(inc|ltd|limited|private|pvt|llp|plc|co|corp|corporation|company|the|india|global|services|"
    r"solutions|software|systems|technologies|technology|group|bank|n a)\b"
)


def _plain(name: str) -> str:
    s = (name or "").lower().replace("&", " and ")
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return " ".join(s.split())


def norm(name: str) -> str:
    """Company name reduced to the words that identify it."""
    return " ".join(_SUFFIX.sub(" ", _plain(name)).split())


@dataclass
class Employer:
    rank: int
    name: str
    score: int
    confidence: str
    status: str
    hiring: str
    feed: str = ""
    every: int = 0
    aliases: list[str] = field(default_factory=list)
    tier: str = ""
    note: str = ""

    REFERENCE = "Reference"

    @property
    def shortlisted(self) -> bool:
        return self.status == "Verified shortlist"

    @property
    def is_reference(self) -> bool:
        return self.tier == self.REFERENCE

    def label(self, total: int) -> str:
        if self.is_reference:
            return "on your reference list of companies" + (f" ({self.note})" if self.note else "")
        tag = "verified shortlist" if self.shortlisted else "awaiting verification"
        tier = f"{self.tier}, " if self.tier else ""
        return f"#{self.rank} of {total} ({tier}{tag}, employer score {self.score}, hiring evidence {self.hiring.lower()})"


class EmployerList:
    def __init__(self, employers: list[Employer]):
        self.employers = employers
        self._by_key: dict[str, Employer] = {}
        self._full: dict[str, list[str]] = {}
        for e in employers:
            for n in [e.name, *e.aliases]:
                k = norm(n)
                if k:
                    self._by_key.setdefault(k, e)
                    if self._by_key[k] is e:
                        self._full.setdefault(k, []).append(_plain(n))

    def __len__(self) -> int:
        return len(self.employers)

    @property
    def priority(self) -> list[Employer]:
        return [e for e in self.employers if not e.is_reference]

    @property
    def reference(self) -> list[Employer]:
        return [e for e in self.employers if e.is_reference]

    @classmethod
    def load_reference(cls, path: Path) -> "EmployerList":
        """The wider reference list built from your job-market sheets."""
        if not path or not Path(path).exists():
            return cls([])
        out: list[Employer] = []
        with Path(path).open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                try:
                    out.append(Employer(
                        rank=int(row["Ref rank"]),
                        name=row["Company"].strip(),
                        score=0, confidence="", status=Employer.REFERENCE, hiring="",
                        feed=(row.get("Agent feed") or "").strip(),
                        every=int(row.get("Check every (days)") or 0),
                        aliases=[a.strip() for a in (row.get("Name variants") or "").split(";") if a.strip()],
                        tier=Employer.REFERENCE,
                        note=(row.get("Label") or "").strip(),
                    ))
                except (KeyError, ValueError):
                    continue
        return cls(sorted(out, key=lambda e: e.rank))

    @classmethod
    def load_all(cls, priority_path: Path, reference_path: Path | None = None) -> "EmployerList":
        """Priority list first, then reference companies that are not already on it."""
        pri = cls.load(priority_path)
        ref = cls.load_reference(reference_path) if reference_path else cls([])
        extra = [e for e in ref.employers if not pri.lookup(e.name)]
        return cls(pri.employers + extra)

    @classmethod
    def load(cls, path: Path) -> "EmployerList":
        if not path or not Path(path).exists():
            return cls([])
        out: list[Employer] = []
        with Path(path).open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                try:
                    out.append(Employer(
                        rank=int(row["Rank"]),
                        name=row["Company"].strip(),
                        score=int(float(row["Employer priority score"] or 0)),
                        confidence=row.get("Evidence confidence", ""),
                        status=row.get("List status", ""),
                        hiring=row.get("Hiring-frequency classification", "Unknown"),
                        feed=(row.get("Agent feed") or "").strip(),
                        every=int(row.get("Check every (days)") or 0),
                        aliases=[a.strip() for a in (row.get("Aliases") or "").split(";") if a.strip()],
                        tier=(row.get("Tier") or "").strip(),
                    ))
                except (KeyError, ValueError):
                    continue
        return cls(sorted(out, key=lambda e: e.rank))

    def lookup(self, company: str) -> Employer | None:
        k = norm(company)
        if not k:
            return None
        hit = self._by_key.get(k)
        if hit:
            return hit
        # "Citi Pune" or "Deloitte USI" style names: match on the leading words,
        # but only when the full name really starts with the listed name, so
        # "Deutsche Telekom" never matches "Deutsche Bank" (whose key is "deutsche").
        words = k.split()
        plain = _plain(company)
        for n in range(len(words) - 1, 0, -1):
            prefix = " ".join(words[:n])
            hit = self._by_key.get(prefix)
            if hit and len(prefix) >= 3 and any(
                plain == f or plain.startswith(f + " ") for f in self._full.get(prefix, [])
            ):
                return hit
        return None

    def label_for(self, company: str) -> str:
        e = self.lookup(company)
        return e.label(len(self.priority)) if e else ""

    # -- rotation -----------------------------------------------------------

    @staticmethod
    def due(e: Employer, day: date) -> bool:
        if not e.feed or e.every <= 0:
            return False
        if e.every == 1:
            return True
        # A stable offset per employer spreads the slower ones across days.
        offset = zlib.crc32(e.name.encode("utf-8")) % e.every
        return (day.toordinal() + offset) % e.every == 0

    def due_feeds(self, day: date) -> list[Employer]:
        return [e for e in self.employers if self.due(e, day)]


def _board_key(kind: str, entry: str) -> str:
    entry = (entry or "").strip()
    if kind in OTHER_FEED_KINDS:
        # "Company=kind:target" -> "kind:target"
        name, sep, rest = entry.partition("=")
        return (rest if sep and ":" not in name else entry).lower().rstrip("/")
    if kind == "workday":
        _name, sep, rest = entry.partition("=")
        url = rest if sep and "/" not in _name and ":" not in _name else entry
        m = re.search(r"https?://([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([^/?#]+)", url)
        return f"{m.group(1)}/{m.group(3)}".lower() if m else url.lower()
    return entry.lower()


def load_portal_rows(path) -> list[dict]:
    """Rows of data/employers/company_portals.csv (company name + careers portal)."""
    if not path or not Path(path).exists():
        return []
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _add_feed(settings, summary: dict, enabled: set[str], name: str, feed: str) -> None:
    kind, _, target = feed.partition(":")
    if kind not in COLLECTOR_FOR or not target:
        return
    summary["due"] += 1
    collector = COLLECTOR_FOR[kind]
    if collector not in enabled:
        summary["skipped"].append(f"{name} ({collector} collector not enabled)")
        return
    attr = SETTINGS_FIELD[kind]
    boards = list(getattr(settings, attr, []) or [])
    existing = {_board_key(kind, b) for b in boards}
    if kind in OTHER_FEED_KINDS:
        entry = f"{name}={kind}:{target}"
    else:
        entry = f"{name}={target}" if kind == "workday" else target
    if _board_key(kind, entry) in existing:
        return
    boards.append(entry if kind in ("workday", "smartrecruiters", *OTHER_FEED_KINDS) else entry.lower())
    setattr(settings, attr, boards)
    summary["added"].setdefault(kind, []).append(name)


def apply_rotation(settings, day: date, employers: EmployerList | None = None,
                   portals: list[dict] | None = None) -> dict:
    """Add the employer feeds due today to the collectors' board lists.

    Feeds come from the priority and reference lists (by their schedule) and
    from the daily company portal list (every row read as "job feed").
    Returns {"due": n, "added": {kind: [names]}, "skipped": [...], "portals": {...}}.
    Boards already configured in .env are left as they are.
    """
    employers = employers if employers is not None else EmployerList.load_all(
        getattr(settings, "priority_employers_file", None), getattr(settings, "reference_companies_file", None))
    if portals is None:
        # The daily company list with your own careers links applied.
        from core.portals import merged_portal_rows

        portals = merged_portal_rows(settings)
    summary = {"due": 0, "added": {}, "skipped": [], "portals": {}}
    if not getattr(settings, "employer_rotation", True):
        return summary
    enabled = set(getattr(settings, "enabled_collectors", []) or [])
    for e in employers.due_feeds(day):
        _add_feed(settings, summary, enabled, e.name, e.feed)
    if portals:
        how = {}
        for row in portals:
            mode = row.get("How the agent reads it", "")
            how[mode] = how.get(mode, 0) + 1
            if mode == "job feed" and row.get("Agent feed"):
                _add_feed(settings, summary, enabled, row["Company"], row["Agent feed"])
        summary["portals"] = {"companies": len(portals), "job_feed": how.get("job feed", 0),
                              "careers_page": how.get("careers page", 0),
                              "your_links": sum(1 for r in portals if (r.get("Website found via") or "").startswith("your link")),
                              "careers_page_collector_on": "careers_pages" in enabled}
    return summary


def record_discovered(jobs, employers: EmployerList, path: Path, today: str, blocked=None) -> int:
    """Remember employers that appeared in this run but are not on the list.

    Only companies that passed the run's filters are passed in, so this is a
    pool of employers with India openings in your target roles, ready to be
    researched and added to the list. Returns the number of new employers.
    """
    path = Path(path)
    rows: dict[str, dict] = {}
    if path.exists():
        with path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                rows[norm(row.get("company", ""))] = row
    new = 0
    for job in jobs:
        company = (job.company or "").strip()
        k = norm(company)
        if not k or employers.lookup(company):
            continue
        if blocked and blocked(company):
            continue
        row = rows.get(k)
        if row is None:
            row = {"company": company, "first_seen": today, "last_seen": today, "listings": "0", "sources": "",
                   "sample_role": job.role, "sample_location": job.location}
            rows[k] = row
            new += 1
        row["last_seen"] = today
        row["listings"] = str(int(row.get("listings") or 0) + 1)
        srcs = {s for s in (row.get("sources") or "").split(";") if s}
        srcs.add(job.source)
        row["sources"] = ";".join(sorted(srcs))
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(rows.values(), key=lambda r: (-int(r.get("listings") or 0), r["company"].lower()))
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=DISCOVERED_FIELDS)
        w.writeheader()
        for r in ordered:
            w.writerow({k: r.get(k, "") for k in DISCOVERED_FIELDS})
    return new
