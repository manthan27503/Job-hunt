"""Collector registry.

Adding a source is three lines: write a class with a `name` and a `fetch`,
import it, register it. Nothing else in the pipeline needs to know.
"""

from __future__ import annotations

from config import Settings
from collectors.base import Collector, make_client
from collectors.adzuna import AdzunaCollector
from collectors.ats import AshbyCollector, GreenhouseCollector, LeverCollector
from collectors.boards import ArbeitnowCollector, RemoteOkCollector
from collectors.careers import CareersPagesCollector
from collectors.hackernews import HackerNewsCollector
from collectors.jooble import JoobleCollector
from collectors.linkedin import LinkedInCollector
from collectors.other_systems import OtherSystemsCollector
from collectors.sheets import GeminiSheetCollector, GitHubSheetsCollector
from collectors.smartrecruiters import SmartRecruitersCollector
from collectors.workday import WorkdayCollector

REGISTRY: dict[str, type[Collector]] = {
    AdzunaCollector.name: AdzunaCollector,
    JoobleCollector.name: JoobleCollector,
    GreenhouseCollector.name: GreenhouseCollector,
    LeverCollector.name: LeverCollector,
    AshbyCollector.name: AshbyCollector,
    WorkdayCollector.name: WorkdayCollector,
    SmartRecruitersCollector.name: SmartRecruitersCollector,
    HackerNewsCollector.name: HackerNewsCollector,
    RemoteOkCollector.name: RemoteOkCollector,
    ArbeitnowCollector.name: ArbeitnowCollector,
    GitHubSheetsCollector.name: GitHubSheetsCollector,
    GeminiSheetCollector.name: GeminiSheetCollector,
    CareersPagesCollector.name: CareersPagesCollector,
    OtherSystemsCollector.name: OtherSystemsCollector,
    LinkedInCollector.name: LinkedInCollector,
}


def build(settings: Settings) -> list[Collector]:
    """Instantiate the collectors named in ENABLED_COLLECTORS, in that order."""
    out = []
    for name in settings.enabled_collectors:
        cls = REGISTRY.get(name)
        if cls is None:
            continue
        out.append(cls(settings))
    return out


def available() -> list[str]:
    return sorted(REGISTRY)


__all__ = ["REGISTRY", "build", "available", "make_client", "Collector"]
