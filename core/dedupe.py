"""Cross-source duplicate detection.

The same vacancy often arrives twice: once from the employer's own applicant
tracking system and once from an aggregator such as Jooble, or several times
from one aggregator under different search terms. Identity by URL (job_id)
cannot see that, because every source links somewhere different.

Here two records are the same vacancy when the normalised employer and the
normalised title match, unless both carry a requisition id and the ids
differ (large employers post many genuinely separate "Analyst" openings).

The canonical record is the one you can act on most safely: an employer ATS
listing beats an aggregator, a verified-open listing beats an unchecked one,
and otherwise the first one seen wins. The others get dup_of set, are kept in
the record for history, and are left out of the report.
"""

from __future__ import annotations

import re
from collections import defaultdict

from core.models import Job
from enrichment.blocklist import normalize as normalize_company
from intelligence.eligibility import in_india

SOURCE_RANK = {
    "workday": 0, "greenhouse": 0, "lever": 0, "ashby": 0, "smartrecruiters": 0, "other_systems": 0,
    "careers_pages": 1, "adzuna": 2, "jooble": 2, "hackernews": 3, "github_sheets": 3,
}
ATS_SOURCES = {"workday", "greenhouse", "lever", "ashby", "smartrecruiters", "other_systems"}

_BRACKETS = re.compile(r"[\(\[].*?[\)\]]")
_REQ = re.compile(r"\b(?:req(?:uisition)?|job)?\s*(?:id|#)?\s*[a-z]{0,4}[-_]?\d{4,}\b", re.I)
_SEP = re.compile(r"\s+[-–|,:]\s+")
_NOISE = re.compile(r"\b(m/f/d|f/m/d|full[- ]?time|permanent|wfh)\b", re.I)


def normalize_title(title: str) -> str:
    """'Data Analyst - Bangalore (Hybrid) R-12345' -> 'data analyst'."""
    t = (title or "").lower()
    t = _BRACKETS.sub(" ", t)
    t = _REQ.sub(" ", t)
    t = _NOISE.sub(" ", t)
    t = t.replace("&", " and ")
    # Drop trailing " - Bangalore" style parts, but only parts that are just a
    # place. "Analyst, Banking Alliances" and "Analyst, Treasury" are
    # different jobs and must not collapse to "analyst". Seen 2026-10-28: EY's
    # "Associate Consultant - Business Consulting Risk - ... - Pune" lost
    # everything after the first dash, so 30+ different EY jobs became one.
    parts = _SEP.split(t)
    while (len(parts) > 1 and len(" ".join(parts[:-1]).strip()) >= 4 and len(parts[-1].split()) <= 4
           and (in_india(parts[-1]) or re.search(r"\b(remote|hybrid|onsite)\b", parts[-1]))):
        parts.pop()
    t = " ".join(parts)
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    t = re.sub(r"\b(sr)\b", "senior", t)
    t = re.sub(r"\b(jr)\b", "junior", t)
    return " ".join(t.split())


def dedupe_key(job: Job) -> tuple[str, str]:
    return normalize_company(job.company), normalize_title(job.role)


def _canonical_order(job: Job) -> tuple:
    return (
        SOURCE_RANK.get(job.source, 5),
        0 if job.verification == "open" else 1,
        job.first_seen or job.scraped_at or "",
        job.job_id,
    )


def mark_duplicates(jobs: dict[str, Job]) -> int:
    """Set dup_of on every non-canonical copy. Returns how many records are
    duplicates. Closed and expired records are ignored, so a vacancy that was
    reposted after closing is not hidden behind its dead twin."""
    for job in jobs.values():
        job.dup_of = ""

    groups: dict[tuple[str, str], list[Job]] = defaultdict(list)
    for job in jobs.values():
        if job.verification in ("closed", "expired"):
            continue
        key = dedupe_key(job)
        if not key[0] or not key[1]:
            continue
        groups[key].append(job)

    dupes = 0
    for members in groups.values():
        if len(members) < 2:
            continue
        # Split by requisition id: two different req ids are two vacancies.
        by_req: dict[str, list[Job]] = defaultdict(list)
        no_req: list[Job] = []
        for j in members:
            (by_req[j.req_id.strip().upper()] if j.req_id.strip() else no_req).append(j)
        clusters = list(by_req.values()) or [[]]
        # Records without a req id (aggregators) join the best-ranked cluster.
        clusters.sort(key=lambda c: min((_canonical_order(j) for j in c), default=(9,)))
        clusters[0].extend(no_req)
        for cluster in clusters:
            if len(cluster) < 2:
                continue
            cluster.sort(key=_canonical_order)
            canonical = cluster[0]
            for other in cluster[1:]:
                other.dup_of = canonical.job_id
                dupes += 1
                # An aggregator copy tells you where else it is advertised.
                if other.source not in ATS_SOURCES and other.original_source and not canonical.original_source:
                    canonical.original_source = other.original_source
    return dupes
