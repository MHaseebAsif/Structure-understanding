"""Enrichment agent — cache-first homepage/tech/news/DM enrichment."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

import httpx

from exceptions.custom_exception import ExternalServiceError
from repositories import EnrichmentCacheRepository
from services.search_service import SearchResult, SearchService, normalize_domain
from utils.logger import get_logger

logger = get_logger("leadforge.enrichment")

CACHE_TTL_DAYS = 30
HOMEPAGE_TIMEOUT_SECONDS = 8.0
MAX_CONCURRENCY = 5

_TECH_SIGNALS: list[tuple[str, re.Pattern[str]]] = [
    ("wordpress", re.compile(r"wp-content|wordpress", re.I)),
    ("react", re.compile(r"react(?:\.production|\.min)?\.js|_next/static|__NEXT_DATA__", re.I)),
    ("next.js", re.compile(r"_next/static|__NEXT_DATA__", re.I)),
    ("vue", re.compile(r"vue(?:\.runtime)?(?:\.min)?\.js", re.I)),
    ("angular", re.compile(r"ng-version|angular(?:\.min)?\.js", re.I)),
    ("shopify", re.compile(r"cdn\.shopify\.com|Shopify\.theme", re.I)),
    ("hubspot", re.compile(r"js\.hs-scripts\.com|hubspot", re.I)),
    ("salesforce", re.compile(r"salesforce|force\.com", re.I)),
    ("google-analytics", re.compile(r"google-analytics\.com|gtag/js|G-[A-Z0-9]+", re.I)),
    ("cloudflare", re.compile(r"cloudflare|cf-ray", re.I)),
    ("stripe", re.compile(r"js\.stripe\.com", re.I)),
    ("intercom", re.compile(r"widget\.intercom\.io|intercom", re.I)),
]

HomepageFetcher = Callable[[str], Awaitable[tuple[int | None, str, str | None]]]


@dataclass
class EnrichmentStats:
    cache_hits: int = 0
    cache_misses: int = 0
    failures: int = 0
    # (domain, monotonic_ts, "acquire"|"release") for concurrency assertions
    concurrency_events: list[tuple[str, float, str]] = field(default_factory=list)


async def default_fetch_homepage(url: str) -> tuple[int | None, str, str | None]:
    """
    Fetch homepage HTML.

    Returns (status_code, html, error_message). Soft-fails on timeout/403/unreachable.
    """
    headers = {
        "User-Agent": (
            "LeadForgeBot/1.0 (+https://leadforge.local; enrichment)"
        ),
        "Accept": "text/html,application/xhtml+xml",
    }
    try:
        async with httpx.AsyncClient(
            timeout=HOMEPAGE_TIMEOUT_SECONDS,
            follow_redirects=True,
            headers=headers,
        ) as client:
            response = await client.get(url)
            if response.status_code == 403:
                return 403, "", "homepage blocked (403)"
            if response.status_code >= 400:
                return (
                    response.status_code,
                    "",
                    f"homepage HTTP {response.status_code}",
                )
            return response.status_code, response.text or "", None
    except httpx.TimeoutException:
        return None, "", "homepage timeout (8s)"
    except httpx.HTTPError as exc:
        return None, "", f"homepage unreachable: {exc}"


def detect_tech_signals(html: str) -> list[str]:
    found: list[str] = []
    for name, pattern in _TECH_SIGNALS:
        if pattern.search(html):
            found.append(name)
    return found


def _website_for(candidate: dict[str, Any]) -> str:
    website = (candidate.get("website") or "").strip()
    if website and "://" not in website:
        return f"https://{website}"
    return website


def _domain_for(candidate: dict[str, Any]) -> str:
    explicit = (candidate.get("domain") or "").strip().lower()
    if explicit:
        return explicit
    return normalize_domain(candidate.get("website") or "")


async def _search_safe(
    search_service: SearchService, query: str
) -> list[SearchResult]:
    try:
        return await search_service.search(query, num=5)
    except ExternalServiceError as exc:
        logger.info("enrichment search soft-fail query=%r err=%s", query, exc.message)
        return []


def _pick_decision_maker(results: list[SearchResult]) -> dict[str, Any] | None:
    for result in results:
        title = result.title.strip()
        if not title:
            continue
        # Heuristic: "Jane Doe - CEO - Company" / "CEO of Company - Jane Doe"
        lower = title.lower()
        role = None
        for marker in ("ceo", "founder", "co-founder", "owner", "managing director"):
            if marker in lower:
                role = marker.replace("-", " ").title()
                break
        name = title.split(" - ")[0].split(" | ")[0].strip()
        if len(name) > 80:
            name = name[:77] + "..."
        return {
            "name": name,
            "title": role or "Leadership",
            "source": result.link,
            "snippet": result.snippet,
        }
    return None


def _pick_news(results: list[SearchResult]) -> str | None:
    if not results:
        return None
    top = results[0]
    snippet = top.snippet or top.title
    return snippet.strip() or None


async def _enrich_one(
    candidate: dict[str, Any],
    *,
    cache_repo: EnrichmentCacheRepository,
    search_service: SearchService,
    fetch_homepage: HomepageFetcher,
    semaphore: asyncio.Semaphore,
    stats: EnrichmentStats,
) -> dict[str, Any]:
    domain = _domain_for(candidate)
    website = _website_for(candidate)
    company_name = str(candidate.get("company_name") or domain or "company")

    if not domain or not website:
        stats.failures += 1
        return {
            **candidate,
            "tech_stack": [],
            "recent_news": None,
            "decision_maker": None,
            "enrichment_error": "missing domain/website",
        }

    cached = await cache_repo.find_valid_by_domain(domain)
    if cached is not None:
        stats.cache_hits += 1
        logger.info("enrichment cache_hit domain=%s", domain)
        data = cached.enrichment_data or {}
        return {
            **candidate,
            "tech_stack": data.get("tech_stack") or [],
            "recent_news": data.get("recent_news"),
            "decision_maker": data.get("decision_maker"),
            "funding": data.get("funding"),
            "enrichment_cached": True,
        }

    stats.cache_misses += 1
    logger.info("enrichment cache_miss domain=%s", domain)

    async with semaphore:
        stats.concurrency_events.append((domain, time.monotonic(), "acquire"))
        try:
            status, html, fetch_error = await fetch_homepage(website)
            tech_stack = detect_tech_signals(html) if html else []

            news_results, funding_results, dm_results = await asyncio.gather(
                _search_safe(search_service, f"{company_name} {domain} news"),
                _search_safe(search_service, f"{company_name} funding OR raised"),
                _search_safe(
                    search_service, f"{company_name} CEO OR founder OR owner"
                ),
            )

            recent_news = _pick_news(news_results)
            funding = _pick_news(funding_results)
            decision_maker = _pick_decision_maker(dm_results)

            errors: list[str] = []
            if fetch_error:
                errors.append(fetch_error)
                stats.failures += 1

            enrichment_data = {
                "tech_stack": tech_stack,
                "recent_news": recent_news,
                "decision_maker": decision_maker,
                "funding": funding,
                "homepage_status": status,
                "errors": errors,
            }

            await cache_repo.upsert(
                domain=domain,
                enrichment_data=enrichment_data,
                expires_at=datetime.now(timezone.utc)
                + timedelta(days=CACHE_TTL_DAYS),
            )

            return {
                **candidate,
                "tech_stack": tech_stack,
                "recent_news": recent_news,
                "decision_maker": decision_maker,
                "funding": funding,
                "enrichment_cached": False,
                "enrichment_error": "; ".join(errors) if errors else None,
            }
        except Exception as exc:  # noqa: BLE001 — never fail the whole batch
            stats.failures += 1
            logger.exception("enrichment failed domain=%s", domain)
            return {
                **candidate,
                "tech_stack": [],
                "recent_news": None,
                "decision_maker": None,
                "enrichment_error": str(exc),
            }
        finally:
            stats.concurrency_events.append((domain, time.monotonic(), "release"))


async def enrich_candidates(
    candidates: list[dict[str, Any]],
    *,
    cache_repo: EnrichmentCacheRepository,
    search_service: SearchService,
    fetch_homepage: HomepageFetcher | None = None,
    max_concurrency: int = MAX_CONCURRENCY,
) -> tuple[list[dict[str, Any]], EnrichmentStats]:
    """
    Enrich candidates with cache-first homepage tech + search-backed signals.

    Parallelized with a semaphore cap (default 5). Per-candidate failures are
    logged and skipped — they do not abort the batch.
    """
    stats = EnrichmentStats()
    if not candidates:
        return [], stats

    fetcher = fetch_homepage or default_fetch_homepage
    semaphore = asyncio.Semaphore(max_concurrency)

    tasks = [
        _enrich_one(
            candidate,
            cache_repo=cache_repo,
            search_service=search_service,
            fetch_homepage=fetcher,
            semaphore=semaphore,
            stats=stats,
        )
        for candidate in candidates
    ]
    enriched = await asyncio.gather(*tasks)
    return list(enriched), stats


def max_observed_concurrency(events: list[tuple[str, float, str]]) -> int:
    """Compute peak in-flight workers from acquire/release timestamp logs."""
    ordered = sorted(events, key=lambda e: e[1])
    current = 0
    peak = 0
    for _domain, _ts, kind in ordered:
        if kind == "acquire":
            current += 1
            peak = max(peak, current)
        elif kind == "release":
            current = max(0, current - 1)
    return peak
