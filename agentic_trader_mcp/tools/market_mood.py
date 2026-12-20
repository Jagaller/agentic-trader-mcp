"""Market-wide mood: CNN Fear & Greed, volatility (VIX) term structure, sector rotation."""

from __future__ import annotations

import asyncio
from typing import Any

import yfinance as yf

from .. import http

FEAR_GREED_URL = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"

# CNN's endpoint rejects requests that don't look like a browser.
_BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "application/json",
    "Referer": "https://www.cnn.com/markets/fear-and-greed",
}

SECTOR_ETFS = {
    "Technology": "XLK", "Financial Services": "XLF", "Healthcare": "XLV", "Energy": "XLE",
    "Industrials": "XLI", "Consumer Cyclical": "XLY", "Consumer Defensive": "XLP",
    "Utilities": "XLU", "Real Estate": "XLRE", "Basic Materials": "XLB",
    "Communication Services": "XLC",
}

_FG_COMPONENTS = [
    "market_momentum_sp500", "stock_price_strength", "stock_price_breadth", "put_call_options",
    "market_volatility_vix", "junk_bond_demand", "safe_haven_demand",
]


async def get_fear_greed() -> dict[str, Any]:
    """CNN Fear & Greed Index: one 0-100 score for overall U.S. market mood
    (0-25 extreme fear, 25-45 fear, 45-55 neutral, 55-75 greed, 75-100 extreme greed),
    built from 7 parts: momentum, new highs vs lows, breadth, put/call ratio, VIX,
    junk-bond demand and safe-haven demand. Includes week/month/year-ago values.
    """
    key = "fear_greed"
    data = http.cache_get(key, 900)
    if data is None:
        async with http.client(_BROWSER_HEADERS) as c:
            r = await c.get(FEAR_GREED_URL)
            r.raise_for_status()
            data = http.cache_put(key, r.json())
    fg = data["fear_and_greed"]
    parts = {
        k: {"score": round(data[k]["score"], 1), "rating": data[k]["rating"]}
        for k in _FG_COMPONENTS if isinstance(data.get(k), dict) and "score" in data[k]
    }
    return {
        "score": round(fg["score"], 1),
        "rating": fg["rating"],
        "as_of": fg.get("timestamp"),
        "previous_close": round(fg.get("previous_close", 0), 1),
        "one_week_ago": round(fg.get("previous_1_week", 0), 1),
        "one_month_ago": round(fg.get("previous_1_month", 0), 1),
        "one_year_ago": round(fg.get("previous_1_year", 0), 1),
        "components": parts,
    }


def _last_closes(tickers: list[str], period: str = "6mo"):
    df = yf.download(tickers, period=period, interval="1d", auto_adjust=True,
                     progress=False, threads=True)
    closes = (df["Close"] if "Close" in df else df).dropna(how="all")
    if closes.empty:
        raise RuntimeError(f"Yahoo Finance returned no price data for {', '.join(tickers)} "
                           "(network blocked, rate-limited, or market data unavailable)")
    # Yahoo sometimes drops one ticker from a batch ("possibly delisted"); retry those alone once.
    if hasattr(closes, "columns"):
        for t in [t for t in tickers if t not in closes.columns or closes[t].dropna().empty]:
            one = yf.download(t, period=period, interval="1d", auto_adjust=True, progress=False)
            if not one.empty:
                col = one["Close"]
                closes[t] = col.iloc[:, 0] if hasattr(col, "columns") else col
    return closes


async def get_volatility_structure() -> dict[str, Any]:
    """Fear gauge from the VIX family (expected S&P 500 volatility, in annualized percent):
    VIX9D (9-day), VIX (30-day), VIX3M (3-month), and VVIX (volatility of VIX).

    Normal calm markets: VIX9D < VIX < VIX3M ("contango"). When short-term VIX rises
    above longer-term ("backwardation", ratio VIX/VIX3M > 1), traders are paying up for
    immediate protection: a stress signal.
    """
    closes = await asyncio.to_thread(_last_closes, ["^VIX9D", "^VIX", "^VIX3M", "^VVIX"], "3mo")
    last = closes.iloc[-1]
    vix, vix3m, vix9d = last.get("^VIX"), last.get("^VIX3M"), last.get("^VIX9D")
    ratio = round(vix / vix3m, 3) if vix and vix3m else None
    vix_series = closes["^VIX"].dropna()
    pct_rank = round((vix_series < vix).mean() * 100, 1) if vix else None
    return {
        "as_of": str(closes.index[-1].date()),
        "vix9d": round(float(vix9d), 2) if vix9d else None,
        "vix": round(float(vix), 2) if vix else None,
        "vix3m": round(float(vix3m), 2) if vix3m else None,
        "vvix": round(float(last.get("^VVIX")), 2) if last.get("^VVIX") else None,
        "vix_to_vix3m": ratio,
        "structure": None if ratio is None else ("backwardation (stress)" if ratio > 1 else "contango (normal)"),
        "vix_percentile_3mo": pct_rank,
        "above_30_fear_spike": bool(vix and vix > 30),
    }


async def get_sector_rotation() -> dict[str, Any]:
    """Which sectors money is flowing into: 1-week, 1-month and 3-month returns (percent)
    of the 11 S&P sector ETFs vs the S&P 500 (SPY), ranked by 1-month return, plus
    whether each is above its 20-day and 50-day average price.
    """
    tickers = list(SECTOR_ETFS.values()) + ["SPY"]
    closes = await asyncio.to_thread(_last_closes, tickers, "6mo")

    def ret(s, n):
        s = s.dropna()
        return round((s.iloc[-1] / s.iloc[-1 - n] - 1) * 100, 2) if len(s) > n else None

    rows, missing = [], []
    for name, etf in list(SECTOR_ETFS.items()) + [("S&P 500", "SPY")]:
        s = closes[etf].dropna() if etf in closes.columns else closes.iloc[:0, 0]
        if len(s) < 22:
            missing.append(etf)
            continue
        rows.append({
            "sector": name, "etf": etf,
            "return_1w": ret(s, 5), "return_1m": ret(s, 21), "return_3m": ret(s, 63),
            "above_20d_avg": bool(s.iloc[-1] > s.tail(20).mean()),
            "above_50d_avg": bool(s.iloc[-1] > s.tail(50).mean()),
        })
    if not any(r["etf"] == "SPY" for r in rows):
        raise RuntimeError("Yahoo Finance returned no SPY prices")
    spy_1m = next(r["return_1m"] for r in rows if r["etf"] == "SPY")
    for r in rows:
        r["vs_spy_1m"] = round(r["return_1m"] - spy_1m, 2) if r["return_1m"] is not None and spy_1m is not None else None
    sectors = sorted([r for r in rows if r["etf"] != "SPY"], key=lambda r: r["return_1m"] or -999, reverse=True)
    return {
        "as_of": str(closes.index[-1].date()),
        "spy": next(r for r in rows if r["etf"] == "SPY"),
        "sectors_ranked_by_1m": sectors,
        "strongest_3": [r["sector"] for r in sectors[:3]],
        "missing": missing,
        **({"errors": f"no price data for {', '.join(missing)}; those sectors are left out"} if missing else {}),
    }
