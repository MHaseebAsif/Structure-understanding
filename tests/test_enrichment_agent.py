import asyncio
import time
from typing import Any

import pytest

from models import EnrichmentCache
from repositories import EnrichmentCacheRepository
from services.agents.enrichment_agent import (
    detect_tech_signals,
    enrich_candidates,
    max_observed_concurrency,
)
from services.search_service import SearchResult, SearchService


class _SearchStub:
    async def search(self, query: str, *, num: int = 10) -> list[SearchResult]:
        q = query.lower()
        if "ceo" in q or "founder" in q:
            return [
                SearchResult(
                    title="Ada Lovelace - CEO - Example Co",
                    link="https://linkedin.com/in/ada",
                    snippet="CEO of Example Co",
                )
            ]
        if "funding" in q or "raised" in q:
            return [
                SearchResult(
                    title="Example Co raises Series A",
                    link="https://techcrunch.com/example",
                    snippet="Raised $10M Series A",
                )
            ]
        if "news" in q:
            return [
                SearchResult(
                    title="Example Co opens new office",
                    link="https://news.example/story",
                    snippet="Opened Austin office in 2025",
                )
            ]
        return []


def _html_for(domain: str) -> str:
    # Distinct tech fingerprints per domain for assertion.
    fingerprints = {
        "acme.example": "<html><script src='/wp-content/x.js'></script>wordpress</html>",
        "beta.example": "<html><script src='/_next/static/chunks/main.js'></script></html>",
        "gamma.example": "<html>cdn.shopify.com theme</html>",
        "delta.example": "<html><script src='https://js.stripe.com/v3'></script></html>",
        "epsilon.example": "<html>gtag/js?id=G-TEST hubspot</html>",
    }
    return fingerprints.get(domain, "<html>ok</html>")


async def _fake_fetch(url: str) -> tuple[int | None, str, str | None]:
    if "broken.invalid" in url or "definitely-down.example" in url:
        await asyncio.sleep(0.01)
        return None, "", "homepage unreachable: connect error"
    if "blocked.example" in url:
        return 403, "", "homepage blocked (403)"
    # Simulate slow homepage so concurrency is observable.
    await asyncio.sleep(0.15)
    domain = url.split("://", 1)[-1].split("/")[0].removeprefix("www.")
    return 200, _html_for(domain), None


def _candidates(domains: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "id": d,
            "company_name": d.split(".")[0].title() + " Co",
            "website": f"https://{d}",
            "domain": d,
        }
        for d in domains
    ]


@pytest.mark.asyncio
async def test_five_domains_enrich_and_populate_fields(db):
    domains = [
        "acme.example",
        "beta.example",
        "gamma.example",
        "delta.example",
        "epsilon.example",
    ]
    cache_repo = EnrichmentCacheRepository()
    search = SearchService(_SearchStub())

    enriched, stats = await enrich_candidates(
        _candidates(domains),
        cache_repo=cache_repo,
        search_service=search,
        fetch_homepage=_fake_fetch,
    )

    assert len(enriched) == 5
    assert stats.cache_misses == 5
    assert stats.cache_hits == 0

    by_domain = {e["domain"]: e for e in enriched}
    assert "wordpress" in by_domain["acme.example"]["tech_stack"]
    assert "next.js" in by_domain["beta.example"]["tech_stack"]
    assert "shopify" in by_domain["gamma.example"]["tech_stack"]
    assert "stripe" in by_domain["delta.example"]["tech_stack"]
    assert "hubspot" in by_domain["epsilon.example"]["tech_stack"]
    assert by_domain["acme.example"]["recent_news"]
    assert by_domain["acme.example"]["decision_maker"]["name"]
    assert by_domain["acme.example"]["funding"]

    cached_rows = await EnrichmentCache.all()
    assert len(cached_rows) == 5


@pytest.mark.asyncio
async def test_rerun_is_faster_via_cache_hits(db):
    domains = [
        "acme.example",
        "beta.example",
        "gamma.example",
        "delta.example",
        "epsilon.example",
    ]
    cache_repo = EnrichmentCacheRepository()
    search = SearchService(_SearchStub())
    candidates = _candidates(domains)

    t0 = time.perf_counter()
    _, stats1 = await enrich_candidates(
        candidates,
        cache_repo=cache_repo,
        search_service=search,
        fetch_homepage=_fake_fetch,
    )
    first_elapsed = time.perf_counter() - t0

    t1 = time.perf_counter()
    _, stats2 = await enrich_candidates(
        candidates,
        cache_repo=cache_repo,
        search_service=search,
        fetch_homepage=_fake_fetch,
    )
    second_elapsed = time.perf_counter() - t1

    assert stats1.cache_misses == 5
    assert stats2.cache_hits == 5
    assert stats2.cache_misses == 0
    assert await EnrichmentCache.all().count() == 5
    assert second_elapsed < first_elapsed
    # Second pass should skip the 0.15s homepage sleeps.
    assert second_elapsed < 0.2


@pytest.mark.asyncio
async def test_broken_url_does_not_stop_batch(db):
    domains = [
        "acme.example",
        "beta.example",
        "definitely-down.example",
        "gamma.example",
        "delta.example",
    ]
    enriched, stats = await enrich_candidates(
        _candidates(domains),
        cache_repo=EnrichmentCacheRepository(),
        search_service=SearchService(_SearchStub()),
        fetch_homepage=_fake_fetch,
    )

    assert len(enriched) == 5
    broken = next(e for e in enriched if e["domain"] == "definitely-down.example")
    assert broken.get("enrichment_error")
    ok = [e for e in enriched if e["domain"] != "definitely-down.example"]
    assert all(e.get("tech_stack") is not None for e in ok)
    assert any(e["tech_stack"] for e in ok)
    assert stats.failures >= 1


@pytest.mark.asyncio
async def test_concurrency_cap_of_five_is_respected(db):
    # 8 candidates with slow fetches — peak in-flight must be <= 5.
    domains = [f"site{i}.example" for i in range(8)]
    for d in domains:
        # ensure html fingerprint map misses still return 200 + sleep
        pass

    _, stats = await enrich_candidates(
        _candidates(domains),
        cache_repo=EnrichmentCacheRepository(),
        search_service=SearchService(_SearchStub()),
        fetch_homepage=_fake_fetch,
        max_concurrency=5,
    )

    peak = max_observed_concurrency(stats.concurrency_events)
    assert peak <= 5
    assert peak >= 1
    # With 8 slow tasks and cap 5, we should observe the cap saturated.
    assert peak == 5


def test_detect_tech_signals_unit():
    html = "<html><script src='/_next/static/x.js'></script>js.stripe.com</html>"
    signals = detect_tech_signals(html)
    assert "next.js" in signals
    assert "stripe" in signals
