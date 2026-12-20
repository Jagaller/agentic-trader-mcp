"""Sentiment history: one compact reading per (day, ticker, kind), kept for config.SENTIMENT_HISTORY_DAYS.

Prices can be downloaded again at any time; what sentiment looked like on a past day can't.
Every sentiment tool saves a small summary of its result here, so Hermes can later ask
"what did StockTwits / analysts / Fear & Greed look like before this move?".
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import sqlite3
from typing import Any, Callable
from zoneinfo import ZoneInfo

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    date        TEXT NOT NULL,      -- trading day, YYYY-MM-DD (U.S. Eastern)
    ticker      TEXT NOT NULL,      -- '' for market-wide readings
    kind        TEXT NOT NULL,      -- fear_greed, stocktwits, analyst, proof, ...
    recorded_at TEXT NOT NULL,      -- UTC time of the latest reading that day
    data        TEXT NOT NULL,      -- JSON summary
    PRIMARY KEY (date, ticker, kind)
);
CREATE INDEX IF NOT EXISTS readings_ticker_kind ON readings (ticker, kind, date);
"""


def _connect() -> sqlite3.Connection:
    config.SENTIMENT_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.SENTIMENT_DB, timeout=10)
    conn.executescript(SCHEMA)
    return conn


def _today() -> str:
    # U.S. Eastern date, so evening readings count toward that trading day.
    return dt.datetime.now(ZoneInfo("America/New_York")).date().isoformat()


def record(kind: str, ticker: str | None, data: dict[str, Any]) -> None:
    """Save (or replace) today's reading. Never raises: history must not break a tool."""
    try:
        with _connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO readings VALUES (?, ?, ?, ?, ?)",
                (_today(), (ticker or "").upper(), kind,
                 dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                 json.dumps(data, default=str, separators=(",", ":"))),
            )
    except Exception:
        pass


def recorded(kind: str, summarize: Callable[[dict], dict], ticker_arg: str | None = "ticker"):
    """Decorator for async tools: after a successful call, save summarize(result)."""
    def wrap(fn):
        @functools.wraps(fn)
        async def inner(*args, **kwargs):
            result = await fn(*args, **kwargs)
            try:
                if isinstance(result, dict) and "error" not in result:
                    ticker = kwargs.get(ticker_arg) if ticker_arg else None
                    if ticker is None and ticker_arg and args:
                        ticker = args[0]
                    record(kind, ticker, summarize(result))
            except Exception:
                pass
            return result
        return inner
    return wrap


def prune(older_than_days: float) -> int:
    cutoff = (dt.date.today() - dt.timedelta(days=older_than_days)).isoformat()
    with _connect() as conn:
        return conn.execute("DELETE FROM readings WHERE date < ?", (cutoff,)).rowcount


def drop_oldest_day() -> int:
    with _connect() as conn:
        row = conn.execute("SELECT MIN(date) FROM readings").fetchone()
        if not row or not row[0]:
            return 0
        return conn.execute("DELETE FROM readings WHERE date = ?", (row[0],)).rowcount


async def get_sentiment_history(
    ticker: str | None = None,
    kind: str | None = None,
    days: int = 180,
    limit: int = 500,
) -> dict[str, Any]:
    """Past sentiment readings saved by this server, oldest first: one per day per
    stock per kind. Use it to compare today's sentiment with what came before a move.

    ticker: a stock (e.g. 'NVDA'), or omit for all; use '' for market-wide readings.
    kind: fear_greed, volatility, sector_rotation, stocktwits_trending, stocktwits,
          analyst, options, short_interest, attention, news_sentiment, proof; omit for all.
    """
    cutoff = (dt.date.today() - dt.timedelta(days=max(1, days))).isoformat()
    sql = "SELECT date, ticker, kind, recorded_at, data FROM readings WHERE date >= ?"
    params: list[Any] = [cutoff]
    if ticker is not None:
        sql += " AND ticker = ?"
        params.append(ticker.upper())
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    sql += " ORDER BY date, ticker, kind LIMIT ?"
    params.append(max(1, min(limit, 5000)))
    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()
        first = conn.execute("SELECT MIN(date) FROM readings").fetchone()[0]
    return {
        "history_starts": first,
        "rows": [{"date": d, "ticker": t or None, "kind": k, "recorded_at": r, **json.loads(j)}
                 for d, t, k, r, j in rows],
    }
