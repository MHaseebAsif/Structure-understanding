"""Discovery agent — ICP → search queries → deduped company candidates."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from config.constants import AgentName, AgentStepStatus
from exceptions.custom_exception import ExternalServiceError
from repositories import AgentStepLogRepository
from services.search_service import SearchResult, SearchService, normalize_domain

# Domains that are rarely the company's own site in local/biz discovery SERPs.
_SKIP_DOMAINS = frozenset(
    {
        "facebook.com",
        "instagram.com",
        "linkedin.com",
        "twitter.com",
        "x.com",
        "youtube.com",
        "yelp.com",
        "yellowpages.com",
        "reddit.com",
        "wikipedia.org",
        "craigslist.org",
        "google.com",
        "maps.google.com",
        "apple.com",
        "play.google.com",
        # B2B directory / listing / freelance-marketplace / review-aggregator
        # sites — these rank a "profile page" for a company that isn't the
        # company's own site, and several different companies' profiles all
        # live on the SAME domain, so they slip past domain-based dedup and
        # inflate the candidate count with pages ABOUT companies rather than
        # distinct companies to actually reach out to.
        "clutch.co",
        "designrush.com",
        "upwork.com",
        "fiverr.com",
        "freelancer.com",
        "goodfirms.co",
        "rightfirms.co",
        "techbehemoths.com",
        "g2.com",
        "capterra.com",
        "trustpilot.com",
        "glassdoor.com",
        "indeed.com",
        "crunchbase.com",
        "sortlist.com",
        "expertise.com",
        "kaggle.com",
        "medium.com",
        "quora.com",
        "pinterest.com",
        "tiktok.com",
        "bebee.com",
    }
)

# Institutional TLD suffixes that are never a prospective B2B lead — a
# government trade-authority or university page ranking for an industry
# query is not a company to reach out to, in any country.
_SKIP_TLD_SUFFIXES = (".gov", ".gov.pk", ".edu", ".ac.uk", ".ac.in", ".mil")


def build_query_variations(icp: dict[str, Any]) -> list[str]:
    """Build 3–5 search queries from ICP fields."""
    industry = str(icp.get("industry") or "").strip()
    location = str(icp.get("location") or "").strip()
    company_size = str(icp.get("company_size") or "").strip()
    keywords = [str(k).strip() for k in (icp.get("keywords") or []) if str(k).strip()]

    base = " ".join(p for p in (industry, location) if p).strip() or "companies"
    variations: list[str] = []

    # Keyword-specific queries go FIRST — the user named them for a reason
    # (narrowing to exactly what they care about), so they must actually run
    # and their matches actually get crawled, not get appended after the
    # generic queries where they can be crowded out of the query cap below
    # or never even searched because discovery already hit target_count
    # off the generic queries alone.
    for kw in keywords[:3]:
        if industry and location:
            variations.append(f"{kw} {industry} in {location}")
        elif industry:
            variations.append(f"{kw} {industry}")
        elif location:
            variations.append(f"{kw} companies in {location}")
        else:
            variations.append(kw)

    if industry and location:
        variations.append(f"{industry} in {location}")
        # Covers the common case where "industry" is really a specific
        # brand/company name (e.g. a user's own company, given as a
        # reference point) rather than a category noun phrase — "X in Y"
        # alone searches for literal mentions of X, which for a niche brand
        # name returns thin/unrelated results instead of its actual peers.
        variations.append(f"companies like {industry} in {location}")
        variations.append(f"{industry} {location}")
        variations.append(f"best {industry} near {location}")
    elif industry:
        variations.append(industry)
        variations.append(f"companies like {industry}")
        variations.append(f"{industry} companies")
    else:
        variations.append(base)

    if company_size and industry and location:
        variations.append(f"{industry} {location} {company_size}")

    # Dedupe while preserving order; keep 3–5 queries.
    seen: set[str] = set()
    unique: list[str] = []
    for q in variations:
        normalized = " ".join(q.split()).lower()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        unique.append(" ".join(q.split()))
        if len(unique) >= 5:
            break

    while len(unique) < 3 and base:
        filler = f"{base} businesses" if len(unique) == 0 else f"{base} directory"
        key = filler.lower()
        if key not in seen:
            seen.add(key)
            unique.append(filler)
        else:
            break

    return unique[:5]


def _matches_keyword(domain: str, keywords: list[str]) -> bool:
    """True when a candidate's own domain is basically the keyword itself
    (e.g. domain 'cyberify.co' for keyword 'cyberify') — an exact brand
    match like that should always rank first, not be left to chance based
    on wherever the search engine happened to place it in its results."""
    core = domain.split(".")[0].replace("-", "").replace("_", "")
    stripped_domain = domain.replace("-", "").replace("_", "").replace(".", "")
    for kw in keywords:
        squashed = kw.replace(" ", "").replace("-", "").replace("_", "")
        if not squashed:
            continue
        if squashed == core or squashed in stripped_domain:
            return True
    return False


def _is_skippable_domain(domain: str) -> bool:
    if not domain:
        return True
    if domain in _SKIP_DOMAINS:
        return True
    if any(domain.endswith(suffix) for suffix in _SKIP_TLD_SUFFIXES):
        return True
    return any(domain.endswith(f".{blocked}") for blocked in _SKIP_DOMAINS)


def candidate_from_result(result: SearchResult) -> dict[str, Any] | None:
    domain = result.domain
    if _is_skippable_domain(domain):
        return None
    website = result.link
    parsed = urlparse(website if "://" in website else f"https://{website}")
    clean_url = f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else website
    return {
        "id": domain,
        "company_name": result.title.split(" - ")[0].split(" | ")[0].strip(),
        "website": clean_url,
        "domain": domain,
        "snippet": result.snippet,
    }


async def _log_discovery_error(
    step_log_repo: AgentStepLogRepository,
    pipeline_run_id: int,
    message: str,
) -> None:
    steps = await step_log_repo.list_by_pipeline(pipeline_run_id)
    step = next((s for s in steps if s.agent_name == AgentName.DISCOVERY), None)
    if step is None:
        return
    # Keep status as running; graph marks done afterward without clearing error_message.
    await step_log_repo.update_status(
        step.id,
        AgentStepStatus.RUNNING,
        error_message=message,
    )


async def discover_candidates(
    icp: dict[str, Any],
    *,
    search_service: SearchService,
    step_log_repo: AgentStepLogRepository,
    pipeline_run_id: int,
) -> list[dict[str, Any]]:
    """
    Run discovery: 3–5 ICP query variations → search → dedupe by domain →
    stop at target_count. On ExternalServiceError, log and return [].
    """
    target_count = max(1, int(icp.get("target_count") or 1))
    queries = build_query_variations(icp)

    seen_domains: set[str] = set()
    candidates: list[dict[str, Any]] = []
    # A little slack above target_count so a query's later results (where an
    # exact keyword match can land, e.g. position 9 of 10) still get a
    # chance to be collected before the pool is truncated below — the
    # keyword-priority sort then decides what actually survives the cut.
    pool_cap = max(target_count * 3, target_count + 10)

    try:
        for query in queries:
            if len(candidates) >= pool_cap:
                break
            results = await search_service.search(query, num=10)
            # Process the WHOLE page before deciding whether another query
            # is needed — stopping mid-page as soon as target_count is hit
            # can cut a query off just before its exact-keyword match.
            for result in results:
                domain = normalize_domain(result.link)
                if not domain or domain in seen_domains or _is_skippable_domain(domain):
                    continue
                candidate = candidate_from_result(result)
                if candidate is None:
                    continue
                seen_domains.add(domain)
                candidates.append(candidate)
            if len(candidates) >= target_count:
                break
    except ExternalServiceError as exc:
        await _log_discovery_error(
            step_log_repo, pipeline_run_id, exc.message
        )
        return []

    keywords = [str(k).strip().lower() for k in (icp.get("keywords") or []) if str(k).strip()]
    if keywords:
        candidates.sort(key=lambda c: 0 if _matches_keyword(c["domain"], keywords) else 1)

    return candidates[:target_count]
