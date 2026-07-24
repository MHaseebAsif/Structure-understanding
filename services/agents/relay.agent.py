"""Relay agent — visits each site to extract a real contact email."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable
from urllib.parse import urljoin, urlparse

from utils.logger import get_logger

logger = get_logger("leadforge.relay")

PAGE_TIMEOUT_SECONDS = 8.0
MAX_CONCURRENCY = 5
CONTACT_PATHS: tuple[str, ...] = ("/contact", "/contact-us", "/about", "/team")

HomepageFetcher = Callable[[str], Awaitable[tuple[int | None, str, str | None]]]

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")

_NOISE_DOMAINS = frozenset(
    {
        "example.com",
        "domain.com",
        "yourdomain.com",
        "sentry.io",
        "wixpress.com",
        "godaddy.com",
        "schema.org",
        "w3.org",
    }
)

_NOISE_LOCAL_PARTS = frozenset({"noreply", "no-reply", "donotreply"})

_NOISE_SUFFIXES = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".css",
    ".js",
)


@dataclass
class RelayStats:
    found: int = 0
    not_found: int = 0
    failures: int = 0
    concurrency_events: list[tuple[str, float, str]] = field(default_factory=list)


def extract_emails(html: str) -> list[str]:
    if not html:
        return []
    seen: list[str] = []
    for match in _EMAIL_RE.findall(html):
        candidate = match.strip().strip(".,;:")
        if candidate.lower().endswith(_NOISE_SUFFIXES):
            continue
        local, _, domain = candidate.partition("@")
        if not domain or domain.lower() in _NOISE_DOMAINS:
            continue
        if local.lower() in _NOISE_LOCAL_PARTS:
            continue
        # Real domains always end in an alphabetic TLD — this rejects
        # version-pin strings like "stimulus@3.2.2" that the regex would
        # otherwise treat as a valid address.
        tld = domain.rsplit(".", 1)[-1]
        if not tld.isalpha() or len(tld) < 2:
            continue
        if candidate not in seen:
            seen.append(candidate)
    return seen


def _pick_best_email(emails: list[str], domain: str) -> str | None:
    if not emails:
        return None
    domain = domain.lower()
    for email in emails:
        email_domain = email.rsplit("@", 1)[-1].lower()
        if domain and (email_domain == domain or email_domain.endswith(f".{domain}")):
            return email
    return emails[0]


def _website_for(candidate: dict[str, Any]) -> str:
    website = (candidate.get("website") or "").strip()
    if website and "://" not in website:
        return f"https://{website}"
    return website


def _domain_for(candidate: dict[str, Any]) -> str:
    explicit = (candidate.get("domain") or "").strip().lower()
    if explicit:
        return explicit
    website = _website_for(candidate)
    return urlparse(website).netloc.lower() if website else ""


async def _fetch_page_safe(
    fetch_homepage: HomepageFetcher, url: str
) -> str:
    try:
        _status, html, _error = await fetch_homepage(url)
        return html or ""
    except Exception:  # noqa: BLE001 — soft-fail, never abort the batch
        return ""


async def _relay_one(
    candidate: dict[str, Any],
    *,
    fetch_homepage: HomepageFetcher,
    semaphore: asyncio.Semaphore,
    stats: RelayStats,
) -> dict[str, Any]:
    website = _website_for(candidate)
    domain = _domain_for(candidate)

    if not website:
        stats.failures += 1
        return {**candidate, "contact_email": None}

    async with semaphore:
        try:
            pages_html: list[str] = [await _fetch_page_safe(fetch_homepage, website)]
            for path in CONTACT_PATHS:
                page_url = urljoin(website if website.endswith("/") else website + "/", path.lstrip("/"))
                html = await _fetch_page_safe(fetch_homepage, page_url)
                if html:
                    pages_html.append(html)

            emails: list[str] = []
            for html in pages_html:
                for email in extract_emails(html):
                    if email not in emails:
                        emails.append(email)

            best = _pick_best_email(emails, domain)
            if best:
                stats.found += 1
            else:
                stats.not_found += 1

            return {**candidate, "contact_email": best}
        except Exception:  # noqa: BLE001 — never fail the whole batch
            stats.failures += 1
            logger.exception("relay failed domain=%s", domain)
            return {**candidate, "contact_email": None}


async def find_contact_emails(
    candidates: list[dict[str, Any]],
    *,
    fetch_homepage: HomepageFetcher | None = None,
    max_concurrency: int = MAX_CONCURRENCY,
) -> tuple[list[dict[str, Any]], RelayStats]:
    """
    Visit each candidate's site (+ common contact/about/team pages) and
    extract a real contact email via regex. Never guesses/synthesizes an
    address — leaves ``contact_email`` null when nothing real is found.

    Parallelized with a semaphore cap (default 5). Per-candidate failures are
    logged and skipped — they do not abort the batch.
    """
    stats = RelayStats()
    if not candidates:
        return [], stats

    if fetch_homepage is None:
        from services.agents.enrichment_agent import default_fetch_homepage

        fetch_homepage = default_fetch_homepage

    semaphore = asyncio.Semaphore(max_concurrency)
    tasks = [
        _relay_one(
            candidate,
            fetch_homepage=fetch_homepage,
            semaphore=semaphore,
            stats=stats,
        )
        for candidate in candidates
    ]
    relayed = await asyncio.gather(*tasks)
    return list(relayed), stats
