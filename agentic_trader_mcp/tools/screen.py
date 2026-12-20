"""Whole-market screening through Yahoo Finance's screener (via yfinance)."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

import yfinance as yf
from yfinance import EquityQuery

# Main U.S. exchange codes in Yahoo's screener:
# NMS/NGM/NCM = Nasdaq tiers, NYQ = NYSE, ASE = NYSE American, PCX = NYSE Arca.
US_EXCHANGES = ["NMS", "NGM", "NCM", "NYQ", "ASE", "PCX"]
PAGE = 250  # Yahoo's maximum page size

SortField = Literal[
    "percentchange", "dayvolume", "intradaymarketcap",
    "fiftytwowkpercentchange", "intradayprice",
]

_KEEP = {
    "symbol": "ticker",
    "shortName": "name",
    "regularMarketPrice": "price",
    "regularMarketChangePercent": "change_pct_today",
    "regularMarketVolume": "volume_today",
    "averageDailyVolume3Month": "avg_volume_3m",
    "marketCap": "market_cap",
    "fiftyTwoWeekHigh": "high_52w",
    "fiftyTwoWeekLow": "low_52w",
    "fiftyTwoWeekChangePercent": "change_pct_52w",
    "exchange": "exchange",
    "sector": "sector",
    "industry": "industry",
}


def _row(q: dict[str, Any]) -> dict[str, Any]:
    out = {new: q.get(old) for old, new in _KEEP.items()}
    price, avg = out.get("price"), out.get("avg_volume_3m")
    out["avg_dollar_volume"] = round(price * avg) if price and avg else None
    vol = out.get("volume_today")
    out["relative_volume"] = round(vol / avg, 2) if vol and avg else None
    hi = out.get("high_52w")
    out["pct_below_52w_high"] = round((hi - price) / hi * 100, 2) if hi and price else None
    return out


def build_query(
    min_price: float,
    min_avg_volume: int,
    min_change_pct_today: float | None,
    min_change_pct_52w: float | None,
    min_revenue_growth_pct: float | None,
    min_eps_growth_pct: float | None,
    min_market_cap: float | None,
    sector: str | None,
) -> EquityQuery:
    parts: list[EquityQuery] = [
        EquityQuery("eq", ["region", "us"]),
        EquityQuery("is-in", ["exchange", *US_EXCHANGES]),
        EquityQuery("gte", ["intradayprice", min_price]),
        EquityQuery("gte", ["avgdailyvol3m", min_avg_volume]),
    ]
    if min_change_pct_today is not None:
        parts.append(EquityQuery("gte", ["percentchange", min_change_pct_today]))
    if min_change_pct_52w is not None:
        parts.append(EquityQuery("gte", ["fiftytwowkpercentchange", min_change_pct_52w]))
    if min_revenue_growth_pct is not None:
        parts.append(EquityQuery("gte", ["totalrevenues1yrgrowth.lasttwelvemonths", min_revenue_growth_pct]))
    if min_eps_growth_pct is not None:
        parts.append(EquityQuery("gte", ["epsgrowth.lasttwelvemonths", min_eps_growth_pct]))
    if min_market_cap is not None:
        parts.append(EquityQuery("gte", ["intradaymarketcap", min_market_cap]))
    if sector:
        parts.append(EquityQuery("eq", ["sector", sector]))
    return EquityQuery("and", parts)


async def screen_market(
    min_price: float = 5.0,
    min_avg_volume: int = 300_000,
    min_dollar_volume: float = 20_000_000,
    min_change_pct_today: float | None = None,
    min_change_pct_52w: float | None = None,
    min_revenue_growth_pct: float | None = None,
    min_eps_growth_pct: float | None = None,
    min_market_cap: float | None = None,
    sector: str | None = None,
    sort_by: SortField = "percentchange",
    descending: bool = True,
    max_results: int = 500,
) -> dict[str, Any]:
    """Screen every U.S.-listed stock (NYSE, Nasdaq, NYSE American, NYSE Arca) at once.

    Filters are all optional except the liquidity floor. Percent values are in percent
    (e.g. 4 means +4%). Dollar volume = price x 3-month average daily share volume.
    Returns at most max_results rows (hard cap 2000), plus the total number of matches
    so the agent can report how much of the market it covered.
    """
    max_results = max(1, min(max_results, 2000))
    query = build_query(
        min_price, min_avg_volume, min_change_pct_today, min_change_pct_52w,
        min_revenue_growth_pct, min_eps_growth_pct, min_market_cap, sector,
    )

    def run() -> tuple[list[dict], int]:
        rows: list[dict] = []
        total = 0
        offset = 0
        while len(rows) < max_results:
            resp = yf.screen(query, offset=offset, size=PAGE, sortField=sort_by, sortAsc=not descending)
            quotes = resp.get("quotes", [])
            total = resp.get("total", total)
            rows.extend(_row(q) for q in quotes)
            offset += PAGE
            if len(quotes) < PAGE or offset >= total:
                break
        return rows, total

    rows, total = await asyncio.to_thread(run)
    rows = [r for r in rows if (r["avg_dollar_volume"] or 0) >= min_dollar_volume][:max_results]
    return {
        "universe": "U.S. stocks on NYSE, Nasdaq, NYSE American, NYSE Arca (Yahoo Finance screener)",
        "matches_before_dollar_volume_filter": total,
        "returned": len(rows),
        "truncated": total > max_results,
        "results": rows,
    }


async def run_predefined_screen(
    name: Literal[
        "day_gainers", "day_losers", "most_actives", "small_cap_gainers",
        "aggressive_small_caps", "growth_technology_stocks", "undervalued_growth_stocks",
        "undervalued_large_caps", "most_shorted_stocks", "top_etfs_us", "top_performing_etfs",
    ],
    count: int = 100,
) -> dict[str, Any]:
    """Run one of Yahoo Finance's ready-made lists (e.g. today's top gainers or most active)."""
    count = max(1, min(count, 250))
    resp = await asyncio.to_thread(yf.screen, name, count=count)
    return {"screen": name, "results": [_row(q) for q in resp.get("quotes", [])]}
