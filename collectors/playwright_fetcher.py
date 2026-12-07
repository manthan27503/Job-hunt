"""Playwright-based fetcher for JavaScript-heavy career pages.

Used when static HTML scraping (careers.py) finds 0 jobs but the company
uses a known ATS that renders listings via JavaScript.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
from typing import Any
from urllib.parse import urljoin, urlparse

from playwright.async_api import async_playwright, Browser, BrowserContext, Page, Route, TimeoutError as PlaywrightTimeoutError

from collectors.base import is_no_fetch
from core.runtime import fingerprint

# ATS patterns that require JS rendering
JS_ATS_PATTERNS = {
    "oracle recruiting": {
        "selectors": {
            "job_card": "li.job-tile, div.job-tile, article.job-tile, [data-automation-id='jobTile']",
            "title": "h3, h2, .job-title, [data-automation-id='jobTitle']",
            "link": "a[href*='/job/'], a[href*='/requisition/'], a[data-automation-id='jobTitle']",
            "location": ".job-location, [data-automation-id='jobLocation'], .location",
            "pagination": "button:has-text('Next'), a:has-text('Next'), [data-automation-id='paginationNext']",
            "load_more": "button:has-text('Load more'), button:has-text('Show more'), [data-automation-id='loadMore']",
        },
        "wait_for": "li.job-tile, div.job-tile, [data-automation-id='jobTile']",
    },
    "taleo": {
        "selectors": {
            "job_card": "tr.job-tile, div.job-tile, .job-result, table#jobs tr[data-job-id]",
            "title": ".job-title, a.job-title-link, h3 a",
            "link": "a.job-title-link, a[href*='requisition.jsp'], a[href*='/careersection/']",
            "location": ".job-location, .location, span[itemprop='jobLocation']",
            "pagination": "a:has-text('Next'), a.paging-next, .pagination a:last-child",
            "load_more": "button:has-text('Load More'), a:has-text('Load More')",
        },
        "wait_for": "tr.job-tile, .job-result, table#jobs tr",
    },
    "successfactors": {
        "selectors": {
            "job_card": "div.job-result, li.job-result, article.job-item, [data-careers-list-item='true']",
            "title": "h3 a, .job-title a, a[data-careers-job-title]",
            "link": "a[data-careers-job-title], a[href*='/job/'], a[href*='requisitionId']",
            "location": ".job-location, [data-careers-job-location], .location",
            "pagination": "button:has-text('Next'), a:has-text('Next'), .pagination-next",
            "load_more": "button:has-text('Load more'), button:has-text('Show more jobs')",
        },
        "wait_for": "div.job-result, [data-careers-list-item='true']",
    },
    "icims": {
        "selectors": {
            "job_card": "div.iCIMS_JobsTableRow, tr.iCIMS_JobsTableRow, .job-row",
            "title": ".iCIMS_JobsTableColumnTitle a, .job-title a",
            "link": "a[href*='/jobs/'], a[href*='icims.com/jobs/']",
            "location": ".iCIMS_JobsTableColumnLocation, .job-location",
            "pagination": "a:has-text('Next'), .pagination a:last-child",
            "load_more": "button:has-text('Load More'), a:has-text('View More')",
        },
        "wait_for": "div.iCIMS_JobsTableRow, .job-row",
    },
    "darwinbox": {
        "selectors": {
            "job_card": "div.job-card, .job-listing-item, [data-testid='job-card']",
            "title": "h3 a, .job-title a, [data-testid='job-title'] a",
            "link": "a[href*='/job/'], a[href*='/careers/']",
            "location": ".job-location, [data-testid='job-location']",
            "pagination": "button:has-text('Next'), a:has-text('Next')",
            "load_more": "button:has-text('Load More'), button:has-text('Show More')",
        },
        "wait_for": "div.job-card, .job-listing-item",
    },
    "phenom": {
        "selectors": {
            "job_card": "div.job-tile, article.job-tile, .ph-job-card",
            "title": "h3 a, .job-title a, [data-ph-at-id='job-title'] a",
            "link": "a[data-ph-at-id='job-title'], a[href*='/job/']",
            "location": ".job-location, [data-ph-at-id='job-location']",
            "pagination": "button:has-text('Next'), a:has-text('Next')",
            "load_more": "button:has-text('Load More'), button:has-text('Show More')",
        },
        "wait_for": "div.job-tile, .ph-job-card",
    },
    "keka": {
        "selectors": {
            "job_card": "div.job-card, .job-listing, [data-testid='job-card']",
            "title": "h3 a, .job-title a",
            "link": "a[href*='/job/'], a[href*='/careers/']",
            "location": ".job-location, .location",
            "pagination": "button:has-text('Next'), a:has-text('Next')",
            "load_more": "button:has-text('Load More')",
        },
        "wait_for": "div.job-card, .job-listing",
    },
    "zoho recruit": {
        "selectors": {
            "job_card": "div.job-item, tr.job-row, .zoho-job-card",
            "title": ".job-title a, h3 a",
            "link": "a[href*='/job/'], a[href*='zohorecruit.com']",
            "location": ".job-location, .location",
            "pagination": "a:has-text('Next'), .pagination a:last-child",
            "load_more": "button:has-text('Load More')",
        },
        "wait_for": "div.job-item, .zoho-job-card",
    },
    "workable": {
        "selectors": {
            "job_card": "li.job, div.job, [data-ui='job-card']",
            "title": "h3 a, .job-title a, [data-ui='job-title'] a",
            "link": "a[href*='/job/'], [data-ui='job-title'] a",
            "location": ".job-location, [data-ui='job-location']",
            "pagination": "a:has-text('Next'), .pagination a:last-child",
            "load_more": "button:has-text('Load more')",
        },
        "wait_for": "li.job, [data-ui='job-card']",
    },
    "eightfold": {
        "selectors": {
            "job_card": "div.job-card, .job-listing-item, [data-testid='job-card']",
            "title": "h3 a, .job-title a, [data-testid='job-title'] a",
            "link": "a[href*='/job/'], a[href*='/careers/']",
            "location": ".job-location, [data-testid='job-location']",
            "pagination": "button:has-text('Next'), a:has-text('Next')",
            "load_more": "button:has-text('Load More')",
        },
        "wait_for": "div.job-card, .job-listing-item",
    },
}


# A synchronous wrapper is used by the careers collector, so each worker would
# otherwise launch its own Chromium process. Keep browser processes bounded even
# when the collector is running many company targets in parallel.
_PLAYWRIGHT_WORKERS = max(1, int(os.getenv("CAREERS_PLAYWRIGHT_WORKERS", "2")))
_PLAYWRIGHT_GATE = threading.BoundedSemaphore(_PLAYWRIGHT_WORKERS)
_log = logging.getLogger("jobhunt")


class PlaywrightFetcher:
    """Fetches job listings from JavaScript-rendered career pages."""

    def __init__(self, headless: bool = True, timeout: int = 30000):
        self.headless = headless
        self.timeout = timeout
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None

    async def __aenter__(self):
        self._playwright = await async_playwright().start()
        try:
            self._browser = await self._playwright.chromium.launch(
                headless=self.headless,
                args=["--disable-blink-features=AutomationControlled", "--disable-http2"],
            )
            self._context = await self._browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                viewport={"width": 1366, "height": 768},
                service_workers="block",
            )
            await self._context.route("**/*", self._route_resource)
            return self
        except Exception:
            await self.__aexit__(None, None, None)
            raise

    @staticmethod
    async def _route_resource(route: Route) -> None:
        if route.request.resource_type in {"image", "font", "media"}:
            await route.abort()
        else:
            await route.continue_()

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        try:
            if self._context:
                await self._context.close()
        finally:
            try:
                if self._browser:
                    await self._browser.close()
            finally:
                await self._playwright.stop()

    def _detect_ats(self, url: str, html: str = "") -> str | None:
        """Detect which ATS the page uses."""
        url_lower = url.lower()
        html_lower = html.lower()

        ats_indicators = {
            "oracle recruiting": ["oraclecloud.com", "myworkdayjobs.com", "oracle recruiting", "data-automation-id"],
            "taleo": ["taleo.net", "taleo.com", "requisition.jsp", "taleo"],
            "successfactors": ["successfactors.com", "sapsf.com", "careers.sap", "data-careers-"],
            "icims": ["icims.com", "icims_jobs", "iCIMS_JobsTable"],
            "darwinbox": ["darwinbox.in", "darwinbox.com", "darwinbox"],
            "phenom": ["phenompeople.com", "phenom.com", "ph-job", "data-ph-at-id"],
            "keka": ["keka.com", "keka.io", "keka"],
            "zoho recruit": ["zohorecruit.com", "zoho.recruit", "zoho recruit"],
            "workable": ["workable.com", "apply.workable", "workable"],
            "eightfold": ["eightfold.ai", "eightfold", "eightfold"],
        }

        for ats, indicators in ats_indicators.items():
            for ind in indicators:
                if ind in url_lower or ind in html_lower:
                    return ats
        return None

    async def fetch_jobs(
        self,
        url: str,
        company: str,
        max_pages: int = 5,
        max_jobs: int = 50,
        detail_limit: int = 10,
    ) -> list[dict]:
        """Fetch job listings from a JS-rendered careers page."""
        if not self._context:
            raise RuntimeError("PlaywrightFetcher not initialized. Use async context manager.")

        page = await self._context.new_page()
        jobs: list[dict] = []
        seen_urls = set()

        try:
            # Navigate to the careers page
            await page.goto(url, wait_until="domcontentloaded", timeout=self.timeout)
            await page.wait_for_load_state("domcontentloaded")

            # Get initial HTML to detect ATS
            html = await page.content()
            ats = self._detect_ats(url, html)

            if not ats:
                # Try to find "View all jobs" / "Search jobs" link
                openings_url = await self._find_openings_link(page, url)
                if openings_url:
                    await page.goto(openings_url, wait_until="domcontentloaded", timeout=self.timeout)
                    await page.wait_for_load_state("domcontentloaded")
                    html = await page.content()
                    ats = self._detect_ats(openings_url, html)

            if not ats:
                # Fallback: generic selectors
                ats = "generic"

            config = JS_ATS_PATTERNS.get(ats, JS_ATS_PATTERNS["oracle recruiting"])
            selectors = config["selectors"]
            wait_selector = config["wait_for"]

            # Wait for job cards to appear
            try:
                await page.wait_for_selector(wait_selector, timeout=15000)
            except PlaywrightTimeoutError:
                _log.info("%s: no rendered job cards appeared within 15 seconds", company)

            for page_num in range(max_pages):
                if len(jobs) >= max_jobs:
                    break

                # Extract jobs from current page
                page_jobs = await self._extract_jobs(page, page.url, selectors)
                for job in page_jobs:
                    job_url = job.get("url", "")
                    if job_url and job_url not in seen_urls:
                        seen_urls.add(job_url)
                        jobs.append(job)
                        if len(jobs) >= max_jobs:
                            break

                if len(jobs) >= max_jobs or page_num + 1 >= max_pages:
                    break
                # DOMContentLoaded is already satisfied for AJAX pagination.
                # Wait for the cards themselves to change instead.
                previous_cards = await page.locator(selectors["job_card"]).all_text_contents()
                if not await self._go_to_next_page(page, selectors):
                    break
                try:
                    await page.wait_for_function(
                        """({selector, previous}) => {
                            const cards = Array.from(document.querySelectorAll(selector));
                            return cards.length > 0 && JSON.stringify(cards.map(c => c.textContent)) !== JSON.stringify(previous);
                        }""",
                        arg={"selector": selectors["job_card"], "previous": previous_cards},
                        timeout=10000,
                    )
                except PlaywrightTimeoutError:
                    _log.warning("%s: pagination did not update; retaining %d collected jobs", company, len(jobs))
                    break

            # Fetch details for top jobs
            if detail_limit > 0:
                await self._fetch_details(page, jobs[:detail_limit], url, selectors)

        finally:
            await page.close()

        return jobs

    async def _find_openings_link(self, page: Page, base_url: str) -> str | None:
        """Find 'View all jobs' / 'Search jobs' link on landing page."""
        selectors = [
            "a:has-text('View all jobs')",
            "a:has-text('See all jobs')",
            "a:has-text('Search jobs')",
            "a:has-text('All jobs')",
            "a:has-text('Browse jobs')",
            "a:has-text('Explore careers')",
            "a[href*='/jobs/']",
            "a[href*='/careers/']",
            "a[href*='/search']",
        ]
        for sel in selectors:
            try:
                loc = page.locator(sel).first
                if await loc.count() > 0:
                    href = await loc.get_attribute("href")
                    if href:
                        return urljoin(base_url, href)
            except Exception:
                continue
        return None

    async def _extract_jobs(self, page: Page, base_url: str, selectors: dict) -> list[dict]:
        """Extract job listings from current page."""
        jobs = []
        job_cards = page.locator(selectors["job_card"])
        count = await job_cards.count()

        for i in range(count):
            card = job_cards.nth(i)
            try:
                # Title
                title = ""
                for title_sel in selectors["title"].split(", "):
                    try:
                        title = await card.locator(title_sel).first.inner_text(timeout=2000)
                        if title.strip():
                            break
                    except Exception:
                        continue

                # Link
                link = ""
                for link_sel in selectors["link"].split(", "):
                    try:
                        link = await card.locator(link_sel).first.get_attribute("href", timeout=2000)
                        if link:
                            break
                    except Exception:
                        continue

                # Location
                location = ""
                for loc_sel in selectors["location"].split(", "):
                    try:
                        location = await card.locator(loc_sel).first.inner_text(timeout=2000)
                        if location.strip():
                            break
                    except Exception:
                        continue

                if title and link:
                    jobs.append({
                        "title": title.strip()[:150],
                        "url": urljoin(base_url, link),
                        "location": location.strip()[:200],
                        "posted": "",
                        "description": "",
                    })
            except Exception:
                continue

        return jobs

    async def _go_to_next_page(self, page: Page, selectors: dict) -> bool:
        """Navigate to next page of results."""
        # Try "Load more" button first
        for load_sel in selectors["load_more"].split(", "):
            try:
                btn = page.locator(load_sel).first
                if await btn.count() > 0 and await btn.is_visible():
                    await btn.click()
                    return True
            except Exception:
                continue

        # Try pagination "Next" link
        for next_sel in selectors["pagination"].split(", "):
            try:
                btn = page.locator(next_sel).first
                if await btn.count() > 0 and await btn.is_visible():
                    # Check if disabled
                    disabled = await btn.get_attribute("disabled")
                    aria_disabled = await btn.get_attribute("aria-disabled")
                    if not disabled and aria_disabled != "true":
                        await btn.click()
                        return True
            except Exception:
                continue

        return False

    async def _fetch_details(
        self,
        page: Page,
        jobs: list[dict],
        base_url: str,
        selectors: dict,
    ) -> None:
        """Fetch full job description for top jobs."""
        for job in jobs:
            job_url = job.get("url")
            if not job_url or is_no_fetch(job_url):
                continue

            detail_page = None
            try:
                detail_page = await self._context.new_page()
                await detail_page.goto(job_url, wait_until="domcontentloaded", timeout=self.timeout)
                await detail_page.wait_for_load_state("domcontentloaded")

                # Try JSON-LD first
                ld_json = await detail_page.evaluate("""() => {
                    const scripts = document.querySelectorAll('script[type="application/ld+json"]');
                    for (const s of scripts) {
                        try {
                            const data = JSON.parse(s.textContent);
                            const items = Array.isArray(data) ? data : (data['@graph'] || [data]);
                            for (const item of items) {
                                if (item['@type'] === 'JobPosting') return item;
                            }
                        } catch (e) {}
                    }
                    return null;
                }""")

                if ld_json:
                    job["description"] = ld_json.get("description", "") or ""
                    job["location"] = job["location"] or self._ld_location(ld_json) or ""
                    job["posted"] = job["posted"] or ld_json.get("datePosted", "") or ""
                else:
                    # Fallback: extract visible text
                    text = await detail_page.evaluate("""() => {
                        const main = document.querySelector('main, article, .job-description, .job-detail, [role="main"]');
                        return (main ? main.innerText : document.body.innerText).slice(0, 15000);
                    }""")
                    job["description"] = text[:15000] if text else ""

            except Exception as exc:
                _log.warning("Job detail fetch failed for %s: %s", job_url, exc)
            finally:
                if detail_page is not None:
                    await detail_page.close()

    def _ld_location(self, ld: dict) -> str:
        locs = ld.get("jobLocation") or []
        locs = locs if isinstance(locs, list) else [locs]
        parts = []
        for loc in locs:
            addr = (loc or {}).get("address") or {}
            if isinstance(addr, dict):
                country = addr.get("addressCountry")
                country = country.get("name") if isinstance(country, dict) else country
                parts.append(", ".join(str(x) for x in (addr.get("addressLocality"), addr.get("addressRegion"), country) if x))
        return "; ".join(p for p in parts if p)


async def fetch_with_playwright(
    url: str,
    company: str,
    max_pages: int = 5,
    max_jobs: int = 50,
    detail_limit: int = 10,
    headless: bool = True,
) -> list[dict]:
    """Convenience function to fetch jobs from a JS-rendered careers page."""
    async with PlaywrightFetcher(headless=headless) as fetcher:
        return await fetcher.fetch_jobs(url, company, max_pages, max_jobs, detail_limit)


# Synchronous wrapper for use in existing sync code
def fetch_js_careers_page(
    url: str,
    company: str,
    max_pages: int = 5,
    max_jobs: int = 50,
    detail_limit: int = 10,
) -> list[dict]:
    """Synchronous wrapper for Playwright fetcher."""
    with _PLAYWRIGHT_GATE:
        return asyncio.run(fetch_with_playwright(url, company, max_pages, max_jobs, detail_limit))