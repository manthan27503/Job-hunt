import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip("playwright")
from collectors import playwright_fetcher as pf


def test_browser_gate_bounds_concurrent_launches_and_releases_after_failure(monkeypatch):
    lock = threading.Lock()
    active = peak = 0

    async def fetch(url, company, *args):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            await asyncio.sleep(0.02)
            if company == "broken":
                raise RuntimeError("navigation failed")
            return [{"company": company}]
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(pf, "_PLAYWRIGHT_GATE", threading.BoundedSemaphore(2))
    monkeypatch.setattr(pf, "fetch_with_playwright", fetch)
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(pf.fetch_js_careers_page, "https://example.test", str(i)) for i in range(8)]
        assert all(f.result() for f in futures)
    assert peak == 2
    with pytest.raises(RuntimeError, match="navigation failed"):
        pf.fetch_js_careers_page("https://example.test", "broken")
    assert pf.fetch_js_careers_page("https://example.test", "recovered")


def test_startup_failure_closes_browser_and_transport(monkeypatch):
    browser = MagicMock()
    browser.new_context = AsyncMock(side_effect=RuntimeError("context failed"))
    browser.close = AsyncMock()
    playwright = MagicMock()
    playwright.chromium.launch = AsyncMock(return_value=browser)
    playwright.stop = AsyncMock()
    monkeypatch.setattr(pf, "async_playwright", lambda: MagicMock(start=AsyncMock(return_value=playwright)))
    with pytest.raises(RuntimeError, match="context failed"):
        asyncio.run(pf.PlaywrightFetcher().__aenter__())
    browser.close.assert_awaited_once()
    playwright.stop.assert_awaited_once()


def test_cleanup_stops_transport_even_when_context_close_fails():
    fetcher = pf.PlaywrightFetcher()
    fetcher._context = MagicMock(close=AsyncMock(side_effect=RuntimeError("context lost")))
    fetcher._browser = MagicMock(close=AsyncMock())
    fetcher._playwright = MagicMock(stop=AsyncMock())
    with pytest.raises(RuntimeError, match="context lost"):
        asyncio.run(fetcher.__aexit__(None, None, None))
    fetcher._browser.close.assert_awaited_once()
    fetcher._playwright.stop.assert_awaited_once()


def test_rendered_listing_with_continuous_network_traffic():
    async def run():
        async with pf.PlaywrightFetcher(timeout=2000) as fetcher:
            async def serve(route):
                await route.fulfill(content_type="text/html", body="""
                    <script>
                    setInterval(() => fetch('/heartbeat'), 100);
                    setTimeout(() => {
                        document.body.innerHTML += '<div class="job-tile"><h3>Data Analyst</h3><a href="/job/123">Apply</a><span class="location">India</span></div>';
                    }, 250);
                    </script><body></body>
                """)
            await fetcher._context.route("https://example.test/**", serve)
            jobs = await fetcher.fetch_jobs("https://example.test/careers", "Example", max_pages=1, detail_limit=0)
            assert len(jobs) == 1
            assert jobs[0]["url"] == "https://example.test/job/123"

    asyncio.run(run())
