"""News, press releases, and news tone from free, keyless sources."""

from __future__ import annotations

import asyncio
import datetime as dt
import email.utils
import re
import time
from typing import Any, Literal
from urllib.parse import quote_plus

import httpx

from .. import http

YAHOO_TICKER_RSS = "https://feeds.finance.yahoo.com/rss/2.0/headline?s={t}&region=US&lang=en-US"
GOOGLE_NEWS_RSS = "https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
GDELT_DOC = "https://api.gdeltproject.org/api/v2/doc/doc"
HN_SEARCH = "https://hn.algolia.com/api/v1/search_by_date"

PRESS_WIRES = ["prnewswire.com", "globenewswire.com", "businesswire.com", "accessnewswire.com"]

# Market-wide feeds. Any feed that fails is reported, not fatal; edit freely.
MARKET_FEEDS: dict[str, str] = {
    "cnbc_top_news": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",
    "marketwatch_top": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
    "marketwatch_pulse": "https://feeds.content.dowjones.io/public/rss/mw_marketpulse",
    "google_news_business": "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-US&gl=US&ceid=US:en",
    "seeking_alpha_currents": "https://seekingalpha.com/market_currents.xml",
    "nasdaq_stocks": "https://www.nasdaq.com/feed/rssoutbound?category=Stocks",
    "fed_monetary_policy": "https://www.federalreserve.gov/feeds/press_monetary.xml",
    "fed_speeches": "https://www.federalreserve.gov/feeds/speeches_and_testimony.xml",
    "sec_press": "https://www.sec.gov/news/pressreleases.rss",
}


_SUFFIXES = re.compile(r"[,.]?\s+(inc|incorporated|corp|corporation|co|company|ltd|limited|plc|holdings?|group|n\.?v|s\.?a|ag|class [a-z])\.?$", re.I)


def name_key(company_name: str | None) -> str | None:
    """'Apple Inc.' -> 'Apple', 'NVIDIA Corporation' -> 'NVIDIA'."""
    if not company_name:
        return None
    name = company_name.strip()
    for _ in range(3):
        name = _SUFFIXES.sub("", name).strip()
    return name or None


def is_relevant(item: dict, ticker: str | None, company_name: str | None) -> bool:
    """True when the headline (or its summary) names the company or the ticker."""
    text = f"{item.get('title', '')} {item.get('summary', '')}"
    key = name_key(company_name)
    if key and re.search(rf"\b{re.escape(key)}\b", text, re.I):
        return True
    return bool(ticker and re.search(rf"(?<![A-Za-z])\$?{re.escape(ticker.upper())}\b", text))


def _when(published: str | None) -> dt.datetime | None:
    if not published:
        return None
    try:
        return email.utils.parsedate_to_datetime(published)
    except (TypeError, ValueError):
        try:
            return dt.datetime.fromisoformat(published.replace("Z", "+00:00"))
        except ValueError:
            return None


def _dedupe_sort(items: list[dict], max_items: int) -> list[dict]:
    seen, out = set(), []
    for it in items:
        key = it["title"].lower().split(" - ")[0][:90]
        if key and key not in seen:
            seen.add(key)
            out.append(it)
    epoch = dt.datetime.min.replace(tzinfo=dt.timezone.utc)

    def sort_key(it: dict) -> dt.datetime:
        d = _when(it.get("published"))
        if d is None:
            return epoch
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)

    out.sort(key=sort_key, reverse=True)
    return out[:max_items]


async def _feed(name: str, url: str) -> tuple[str, list[dict] | str]:
    try:
        entries = await http.get_feed(url)
        for e in entries:
            e["feed"] = name
        return name, entries
    except Exception as exc:
        return name, f"failed: {exc}"


async def get_stock_news(
    ticker: str,
    company_name: str | None = None,
    days: int = 7,
    max_items: int = 40,
) -> dict[str, Any]:
    """Recent headlines about one stock, merged from Yahoo Finance and Google News, newest first.

    Pass company_name (e.g. "Nvidia"): it improves matching and drops headlines that
    don't mention the company or ticker (general market stories in the ticker's feed).
    """
    days = max(1, min(days, 30))
    q = f'"{company_name}" OR {ticker} stock' if company_name else f"{ticker} stock"
    results = await asyncio.gather(
        _feed("yahoo_finance", YAHOO_TICKER_RSS.format(t=ticker.upper())),
        _feed("google_news", GOOGLE_NEWS_RSS.format(q=quote_plus(f"{q} when:{days}d"))),
    )
    items, errors = [], {}
    for name, res in results:
        if isinstance(res, str):
            errors[name] = res
        else:
            items.extend(res)
    dropped = 0
    if company_name:
        kept = [i for i in items if is_relevant(i, ticker, company_name)]
        dropped = len(items) - len(kept)
        items = kept
    return {"ticker": ticker.upper(), "items": _dedupe_sort(items, max_items),
            "off_topic_dropped": dropped, "feed_errors": errors}


async def get_press_releases(query: str, days: int = 14, max_items: int = 25) -> dict[str, Any]:
    """Company press releases from the major newswires (PR Newswire, GlobeNewswire,
    Business Wire, ACCESS Newswire). query is a company name or ticker.
    These are primary sources, so they count as a verified catalyst.
    """
    sites = " OR ".join(f"site:{s}" for s in PRESS_WIRES)
    url = GOOGLE_NEWS_RSS.format(q=quote_plus(f'"{name_key(query) or query}" ({sites}) when:{max(1, min(days, 30))}d'))
    name, res = await _feed("press_releases", url)
    if isinstance(res, str):
        return {"query": query, "items": [], "error": res}
    # A company's own release leads with its name ("Acme Announces..."); keep only those.
    kept = [i for i in res if is_relevant({"title": " ".join(i["title"].split()[:3])}, None, query)]
    return {"query": query, "items": _dedupe_sort(kept, max_items), "off_topic_dropped": len(res) - len(kept)}


async def get_market_news(
    feeds: list[str] | None = None,
    max_items: int = 60,
) -> dict[str, Any]:
    """Market-wide headlines from major outlets plus Federal Reserve and SEC press releases.

    feeds: any of the names in MARKET_FEEDS (default: all).
    """
    chosen = {k: v for k, v in MARKET_FEEDS.items() if not feeds or k in feeds}
    results = await asyncio.gather(*(_feed(k, v) for k, v in chosen.items()))
    items, errors = [], {}
    for name, res in results:
        if isinstance(res, str):
            errors[name] = res
        else:
            items.extend(res)
    return {"feeds": list(chosen), "items": _dedupe_sort(items, max_items), "feed_errors": errors}


_gdelt_lock = asyncio.Lock()
_gdelt_last = 0.0
GDELT_GAP = 5.5  # seconds; GDELT allows one request every 5 seconds per IP address


async def _gdelt(mode: str, query: str, span: str, retry: bool = True, **extra) -> Any:
    """One GDELT request, spaced at least GDELT_GAP seconds from every other GDELT
    request in this server (all tools share the limit), retried once after a 429."""
    global _gdelt_last
    params = {"query": query, "timespan": span, "format": "json", "mode": mode, **extra}
    key = f"json:{GDELT_DOC}:{sorted(params.items())}"
    if (hit := http.cache_get(key, 900)) is not None:
        return hit
    attempts = 2 if retry else 1
    for attempt in range(attempts):
        async with _gdelt_lock:
            wait = GDELT_GAP - (time.monotonic() - _gdelt_last)
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                return await http.get_json(GDELT_DOC, params=params, ttl=900)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 429 or attempt == attempts - 1:
                    return {"error": f"{mode}: {exc}"}
            except (httpx.HTTPError, ValueError) as exc:
                return {"error": f"{mode}: {exc}"}
            finally:
                _gdelt_last = time.monotonic()
        await asyncio.sleep(GDELT_GAP)
    return {"error": f"{mode}: rate limited"}


def _series(payload: Any) -> list[dict]:
    if not isinstance(payload, dict) or not payload.get("timeline"):
        return []
    data = payload["timeline"][0].get("data", [])
    return [{"date": d.get("date"), "value": d.get("value")} for d in data]


def _tone_stats(series: list[dict]) -> tuple[float | None, float | None]:
    values = [p["value"] for p in series if isinstance(p["value"], (int, float))]
    if not values:
        return None, None
    recent = values[-max(1, len(values) // 4):]
    return round(sum(values) / len(values), 3), round(sum(recent) / len(recent), 3)


async def gdelt_tone(query: str, days: int = 7) -> dict[str, Any]:
    """Tone only, one GDELT request, no retry (used inside the combined sentiment tools).
    GDELT rate-limits unpredictably, so callers must treat a missing tone as 'no signal'."""
    tone = await _gdelt("timelinetone", query, f"{max(1, min(days, 90))}d", retry=False)
    avg, recent = _tone_stats(_series(tone))
    out: dict[str, Any] = {"query": query, "average_tone": avg, "recent_quarter_tone": recent}
    if isinstance(tone, dict) and "error" in tone:
        out["errors"] = [tone["error"]]
    return out


async def get_news_tone(
    query: str,
    days: int = 7,
    max_articles: int = 25,
) -> dict[str, Any]:
    """How positive or negative worldwide news coverage of a topic is, from GDELT
    (Global Database of Events, Language and Tone), plus coverage volume and sample articles.

    Tone: average article tone, roughly -10 (very negative) to +10 (very positive); near 0 is neutral.
    Volume: share of all monitored news mentioning the query, per time step.
    Use a company name in quotes for precision, e.g. '"Palantir"'. Takes about 15 seconds
    (GDELT allows one request every 5 seconds).
    """
    span = f"{max(1, min(days, 90))}d"
    tone = await _gdelt("timelinetone", query, span)
    vol = await _gdelt("timelinevol", query, span)
    arts = await _gdelt("artlist", query, span, maxrecords=max(1, min(max_articles, 75)), sort="datedesc")
    tone_series = _series(tone)
    avg, recent = _tone_stats(tone_series)
    articles = [
        {"title": a.get("title"), "url": a.get("url"), "domain": a.get("domain"),
         "date": a.get("seendate"), "language": a.get("language")}
        for a in (arts.get("articles", []) if isinstance(arts, dict) else [])
    ]
    return {
        "query": query,
        "timespan": span,
        "average_tone": avg,
        "recent_quarter_tone": recent,
        "tone_timeline": tone_series,
        "volume_timeline": _series(vol),
        "articles": articles,
        "errors": [p["error"] for p in (tone, vol, arts) if isinstance(p, dict) and "error" in p],
    }


async def search_hacker_news(
    query: str,
    days: int = 7,
    kind: Literal["story", "comment"] = "story",
    max_items: int = 30,
) -> dict[str, Any]:
    """Recent Hacker News posts or comments mentioning a query (tech-crowd sentiment,
    useful for tech and AI stocks). Points and comment counts show how much attention it got.
    """
    since = int((dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=max(1, days))).timestamp())
    data = await http.get_json(HN_SEARCH, params={
        "query": query, "tags": kind, "numericFilters": f"created_at_i>{since}",
        "hitsPerPage": max(1, min(max_items, 100)),
    })
    hits = [{
        "title": h.get("title") or h.get("story_title"),
        "text": (h.get("comment_text") or h.get("story_text") or "")[:400],
        "points": h.get("points"),
        "comments": h.get("num_comments"),
        "created": h.get("created_at"),
        "url": h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}",
    } for h in data.get("hits", [])]
    return {"query": query, "items": hits}
