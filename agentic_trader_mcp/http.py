"""Shared HTTP helpers: one client, polite User-Agents, a small time-based cache."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import feedparser
import httpx

from . import config

_cache: dict[str, tuple[float, Any]] = {}
_sec_lock = asyncio.Lock()
_sec_last = 0.0


def cache_get(key: str, ttl: float) -> Any | None:
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < ttl:
        return hit[1]
    return None


def cache_put(key: str, value: Any) -> Any:
    _cache[key] = (time.monotonic(), value)
    return value


def client(headers: dict[str, str] | None = None) -> httpx.AsyncClient:
    base = {"User-Agent": config.HTTP_USER_AGENT}
    base.update(headers or {})
    return httpx.AsyncClient(headers=base, timeout=20.0, follow_redirects=True)


async def get_json(url: str, *, params: dict | None = None, ttl: float = 300) -> Any:
    key = f"json:{url}:{sorted((params or {}).items())}"
    if (hit := cache_get(key, ttl)) is not None:
        return hit
    async with client() as c:
        r = await c.get(url, params=params)
        r.raise_for_status()
        return cache_put(key, r.json())


async def get_feed(url: str, *, ttl: float = 300) -> list[dict]:
    """Fetch an RSS/Atom feed and return its entries as plain dicts."""
    key = f"feed:{url}"
    if (hit := cache_get(key, ttl)) is not None:
        return hit
    async with client() as c:
        r = await c.get(url)
        r.raise_for_status()
    parsed = feedparser.parse(r.content)
    entries = []
    for e in parsed.entries:
        entries.append({
            "title": (e.get("title") or "").strip(),
            "link": e.get("link"),
            "published": e.get("published") or e.get("updated"),
            "summary": (e.get("summary") or "")[:500],
            "source": (e.get("source") or {}).get("title") if isinstance(e.get("source"), dict) else None,
        })
    return cache_put(key, entries)


class SecNotConfigured(RuntimeError):
    pass


async def sec_get(url: str, *, ttl: float = 600, as_text: bool = False) -> Any:
    """GET from SEC EDGAR, identifying ourselves and staying under 10 requests/second."""
    global _sec_last
    if not config.SEC_USER_AGENT:
        raise SecNotConfigured(
            "Set SEC_USER_AGENT to your name and email (e.g. 'Jane Doe jane@example.com'). "
            "The SEC requires it for automated access."
        )
    key = f"sec:{url}:{as_text}"
    if (hit := cache_get(key, ttl)) is not None:
        return hit
    async with _sec_lock:
        wait = 0.15 - (time.monotonic() - _sec_last)
        if wait > 0:
            await asyncio.sleep(wait)
        _sec_last = time.monotonic()
        async with client({"User-Agent": config.SEC_USER_AGENT}) as c:
            r = await c.get(url)
            r.raise_for_status()
    return cache_put(key, r.text if as_text else r.json())
