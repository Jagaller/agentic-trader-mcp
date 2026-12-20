"""Earnings and economic-event calendars (Yahoo Finance via yfinance)."""

from __future__ import annotations

import asyncio
import datetime as dt
import math
from typing import Any

import pandas as pd
import yfinance as yf


def _records(df: pd.DataFrame | None) -> list[dict[str, Any]]:
    if df is None or df.empty:
        return []
    df = df.reset_index()
    out = []
    for rec in df.to_dict(orient="records"):
        clean = {}
        for k, v in rec.items():
            if isinstance(v, (pd.Timestamp, dt.datetime, dt.date)):
                v = v.isoformat()
            elif isinstance(v, float) and math.isnan(v):
                v = None
            clean[str(k)] = v
        out.append(clean)
    return out


def _window(days_ahead: int, start: str | None) -> tuple[dt.date, dt.date]:
    s = dt.date.fromisoformat(start) if start else dt.date.today()
    return s, s + dt.timedelta(days=max(1, min(days_ahead, 31)))


async def get_earnings_calendar(
    days_ahead: int = 7,
    start: str | None = None,
    min_market_cap: float | None = None,
    most_active_only: bool = False,
    limit: int = 200,
) -> dict[str, Any]:
    """Market-wide list of companies reporting earnings in the coming days.

    start is a date like 2026-12-21 (default today); days_ahead is at most 31.
    """
    s, e = _window(days_ahead, start)

    def run():
        cal = yf.Calendars(start=s, end=e)
        return cal.get_earnings_calendar(
            market_cap=min_market_cap, filter_most_active=most_active_only,
            limit=max(1, min(limit, 1000)),
        )

    df = await asyncio.to_thread(run)
    return {"start": s.isoformat(), "end": e.isoformat(), "events": _records(df)}


async def get_next_earnings(tickers: list[str]) -> dict[str, Any]:
    """Next earnings date (and estimates, when Yahoo has them) for specific tickers."""

    def one(t: str) -> dict[str, Any]:
        try:
            cal = yf.Ticker(t).calendar or {}
            dates = cal.get("Earnings Date") or []
            return {
                "ticker": t.upper(),
                "earnings_dates": [d.isoformat() for d in dates],
                "eps_estimate_avg": cal.get("Earnings Average"),
                "revenue_estimate_avg": cal.get("Revenue Average"),
            }
        except Exception as exc:  # one bad ticker shouldn't sink the batch
            return {"ticker": t.upper(), "error": str(exc)}

    results = await asyncio.gather(*(asyncio.to_thread(one, t) for t in tickers[:50]))
    return {"results": list(results)}


async def get_economic_calendar(days_ahead: int = 7, start: str | None = None) -> dict[str, Any]:
    """Upcoming economic releases (e.g. CPI inflation, jobs report, Fed decisions)."""
    s, e = _window(days_ahead, start)
    df = await asyncio.to_thread(lambda: yf.Calendars(start=s, end=e).get_economic_events_calendar())
    return {"start": s.isoformat(), "end": e.isoformat(), "events": _records(df)}
