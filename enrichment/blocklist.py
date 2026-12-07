"""Company blocklist. Applied at collection, before anything else happens.

Predis.ai is the live case: it is the current employer, so it must never
appear as a target employer, in outreach, or in any recommendation. Blocking
at collection rather than at scoring means a blocked company cannot reach the
CSV, the drafts, the digest, or the SQLite view, because it never enters the
pipeline at all.

Matching is on the company field only, and it is deliberately NOT a substring
search over the description. A posting at another company that happens to
mention Predis.ai, for example a competitor analysis, is a legitimate result
and is kept. The employer is what is blocked, not the word.
"""

from __future__ import annotations

import re

_PUNCT = re.compile(r"[^a-z0-9]+")

# Suffixes stripped before comparison so "Predis" matches "Predis.ai",
# "Predis AI Pvt Ltd" and "predis-ai".
SUFFIXES = (
    "ai", "inc", "llc", "ltd", "limited", "pvt", "private", "plc", "corp",
    "corporation", "co", "gmbh", "bv", "sa", "technologies", "technology",
    "tech", "labs", "lab", "software", "solutions", "systems", "india",
)


def normalize(name: str) -> str:
    """Reduce a company name to a comparable core token string."""
    base = _PUNCT.sub(" ", (name or "").lower()).strip()
    parts = [p for p in base.split() if p]
    while parts and parts[-1] in SUFFIXES:
        parts.pop()
    return " ".join(parts)


class Blocklist:
    def __init__(self, names: list[str]):
        self.raw = [n for n in names if n and n.strip()]
        self.keys = {normalize(n) for n in self.raw}
        self.keys.discard("")

    def blocks(self, company: str) -> bool:
        # Exact match on the normalized core only.
        #
        # Normalising already strips corporate and product suffixes, so
        # "Predis.ai", "Predis AI Pvt Ltd" and "predis-ai" all reduce to
        # "predis" and match exactly. A prefix match was tried here and
        # removed: it blocked "Predis Rivals Ltd", which is a different
        # company. Over-blocking silently hides real jobs, so exact is right.
        key = normalize(company)
        return bool(key) and key in self.keys

    def filter(self, jobs: list) -> tuple[list, list]:
        """Return (kept, removed). Removed is reported so a block is visible
        in the run output rather than silently swallowing results."""
        kept, removed = [], []
        for job in jobs:
            (removed if self.blocks(getattr(job, "company", "")) else kept).append(job)
        return kept, removed

    def __bool__(self) -> bool:
        return bool(self.keys)

    def __repr__(self) -> str:
        return f"Blocklist({', '.join(sorted(self.raw))})"
