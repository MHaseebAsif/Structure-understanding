"""External search API wrapper — provider is swappable without touching agents."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx

from config.settings import get_settings
from exceptions.custom_exception import ExternalServiceError

SERPER_ENDPOINT = "https://google.serper.dev/search"


@dataclass(frozen=True)
class SearchResult:
    title: str
    link: str
    snippet: str = ""

    @property
    def domain(self) -> str:
        return normalize_domain(self.link)


def normalize_domain(url: str) -> str:
    raw = url.strip()
    if not raw:
        return ""
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    host = (parsed.netloc or parsed.path.split("/")[0]).lower()
    if host.startswith("www."):
        host = host[4:]
    return host


class SearchProvider(Protocol):
    """Interface for a search backend (Serper, mock, …)."""

    async def search(self, query: str, *, num: int = 10) -> list[SearchResult]:
        ...


class SerperSearchProvider:
    """Serper Google organic-results provider (https://serper.dev)."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = SERPER_ENDPOINT,
        timeout: float = 30.0,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._timeout = timeout

    async def search(self, query: str, *, num: int = 10) -> list[SearchResult]:
        headers = {
            "X-API-KEY": self._api_key,
            "Content-Type": "application/json",
        }
        payload = {"q": query, "num": num}
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(
                    self._base_url, headers=headers, json=payload
                )
        except httpx.HTTPError as exc:
            raise ExternalServiceError(f"Search API request failed: {exc}") from exc

        if response.status_code >= 400:
            detail = _safe_error_detail(response)
            raise ExternalServiceError(
                f"Search API error ({response.status_code}): {detail}"
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise ExternalServiceError("Search API returned invalid JSON") from exc

        if isinstance(data, dict) and data.get("message") and not data.get("organic"):
            # Serper often returns {"message": "..."} on auth/quota failures.
            if response.status_code >= 400 or "error" in str(data.get("message")).lower():
                raise ExternalServiceError(f"Search API error: {data['message']}")

        organic = (data.get("organic") if isinstance(data, dict) else None) or []
        results: list[SearchResult] = []
        for item in organic:
            link = (item.get("link") or "").strip()
            title = (item.get("title") or "").strip()
            if not link or not title:
                continue
            results.append(
                SearchResult(
                    title=title,
                    link=link,
                    snippet=(item.get("snippet") or "").strip(),
                )
            )
        return results


# Back-compat alias used by older imports/tests.
SerpAPISearchProvider = SerperSearchProvider


class SearchService:
    """Agent-facing search facade — depends on SearchProvider, not a vendor."""

    def __init__(self, provider: SearchProvider) -> None:
        self._provider = provider

    async def search(self, query: str, *, num: int = 10) -> list[SearchResult]:
        try:
            return await self._provider.search(query, num=num)
        except ExternalServiceError:
            raise
        except Exception as exc:  # noqa: BLE001 — normalize unknown provider failures
            raise ExternalServiceError(f"Search provider failed: {exc}") from exc


def build_search_service(
    *,
    api_key: str | None = None,
    provider: SearchProvider | None = None,
) -> SearchService:
    if provider is not None:
        return SearchService(provider)
    key = api_key if api_key is not None else get_settings().SEARCH_API_KEY
    return SearchService(SerperSearchProvider(api_key=key))


def _safe_error_detail(response: httpx.Response) -> str:
    try:
        data: Any = response.json()
        if isinstance(data, dict):
            if data.get("message"):
                return str(data["message"])
            if data.get("error"):
                return str(data["error"])
    except ValueError:
        pass
    text = (response.text or "").strip()
    return text[:300] if text else response.reason_phrase
