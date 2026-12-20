"""Per-stock sentiment with measurable evidence: StockTwits, analysts, options positioning,
short interest, Wikipedia attention, and the combined proof-of-sentiment check."""

from __future__ import annotations

import asyncio
import datetime as dt
import math
from typing import Any

import pandas as pd
import yfinance as yf

from .. import http
from . import market_mood, news, sec, sentiment

STOCKTWITS_STREAM = "https://api.stocktwits.com/api/2/streams/symbol/{t}.json"
STOCKTWITS_TRENDING = "https://api.stocktwits.com/api/2/trending/symbols.json"
WIKI_SEARCH = "https://en.wikipedia.org/w/api.php"
WIKI_VIEWS = (
    "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/"
    "all-access/user/{article}/daily/{start}/{end}"
)


def _num(v: Any) -> float | None:
    try:
        f = float(v)
        return None if math.isnan(f) else f
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- StockTwits

async def get_stocktwits(ticker: str) -> dict[str, Any]:
    """Latest ~30 StockTwits posts for a stock, with the bullish/bearish tags posters
    chose themselves. bull_ratio = bullish / (bullish + bearish) tagged posts, 0-1.
    posts_per_hour shows how busy the conversation is right now.
    """
    data = await http.get_json(STOCKTWITS_STREAM.format(t=ticker.upper()), ttl=300)
    msgs = data.get("messages", [])
    bull = bear = 0
    items, times = [], []
    for m in msgs:
        tag = ((m.get("entities") or {}).get("sentiment") or {}).get("basic")
        bull += tag == "Bullish"
        bear += tag == "Bearish"
        created = m.get("created_at")
        if created:
            times.append(dt.datetime.fromisoformat(created.replace("Z", "+00:00")))
        items.append({
            "created": created, "tag": tag, "text": (m.get("body") or "")[:280],
            "likes": (m.get("likes") or {}).get("total", 0),
            "user_followers": (m.get("user") or {}).get("followers"),
        })
    span_h = (max(times) - min(times)).total_seconds() / 3600 if len(times) > 1 else None
    sym = data.get("symbol") or {}
    return {
        "ticker": ticker.upper(),
        "watchlist_count": sym.get("watchlist_count"),
        "posts": len(msgs),
        "bullish_tagged": bull,
        "bearish_tagged": bear,
        "bull_ratio": round(bull / (bull + bear), 3) if bull + bear else None,
        "posts_per_hour": round(len(msgs) / span_h, 2) if span_h else None,
        "messages": items,
    }


async def get_stocktwits_trending() -> dict[str, Any]:
    """The 30 stocks trending on StockTwits right now (retail attention), with watchlist counts."""
    data = await http.get_json(STOCKTWITS_TRENDING, ttl=300)
    return {"symbols": [{
        "ticker": s.get("symbol"), "name": s.get("title"), "exchange": s.get("exchange"),
        "trending_score": s.get("trending_score"), "watchlist_count": s.get("watchlist_count"),
        "summary": (s.get("trends") or {}).get("summary") if isinstance(s.get("trends"), dict) else None,
    } for s in data.get("symbols", [])]}


# ---------------------------------------------------------------- Analysts

def _analyst_sync(ticker: str, days: int) -> dict[str, Any]:
    t = yf.Ticker(ticker)
    out: dict[str, Any] = {"ticker": ticker.upper(), "days": days}
    since = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=days)

    try:
        ud = t.upgrades_downgrades
        if ud is not None and not ud.empty:
            ud = ud.reset_index()
            date_col = ud.columns[0]
            ud[date_col] = pd.to_datetime(ud[date_col], utc=True)
            recent = ud[ud[date_col] >= since]
            acts = recent.get("Action", pd.Series(dtype=str)).str.lower()
            out["upgrades"] = int((acts == "up").sum())
            out["downgrades"] = int((acts == "down").sum())
            out["rating_changes"] = [{
                "date": str(r[date_col].date()), "firm": r.get("Firm"), "action": r.get("Action"),
                "from": r.get("FromGrade"), "to": r.get("ToGrade"),
                "price_target": _num(r.get("currentPriceTarget")),
                "prior_target": _num(r.get("priorPriceTarget")),
            } for _, r in recent.head(25).iterrows()]
    except Exception as exc:
        out["rating_changes_error"] = str(exc)

    try:
        pt = t.analyst_price_targets or {}
        out["price_targets"] = {k: _num(v) for k, v in pt.items()}
    except Exception as exc:
        out["price_targets_error"] = str(exc)

    try:
        rec = t.recommendations
        if rec is not None and not rec.empty:
            out["recommendation_trend"] = rec.head(4).to_dict(orient="records")
    except Exception as exc:
        out["recommendation_trend_error"] = str(exc)

    for attr, name in (("eps_revisions", "eps_revisions"), ("eps_trend", "eps_trend")):
        try:
            df = getattr(t, attr)
            if df is not None and not df.empty:
                out[name] = {str(i): {k: _num(v) for k, v in row.items()} for i, row in df.iterrows()}
        except Exception as exc:
            out[f"{name}_error"] = str(exc)
    return out


async def get_analyst_sentiment(ticker: str, days: int = 30) -> dict[str, Any]:
    """What Wall Street analysts are doing: upgrades/downgrades and price-target changes
    in the last N days, current price targets, buy/hold/sell counts over 4 months, and
    earnings-estimate revisions (how many analysts raised or cut EPS forecasts in the
    last 7 and 30 days). Rising estimates are among the strongest 'proof' signals.
    """
    return await asyncio.to_thread(_analyst_sync, ticker, max(1, min(days, 365)))


# ---------------------------------------------------------------- Options positioning

def _options_sync(ticker: str, expirations: int) -> dict[str, Any]:
    t = yf.Ticker(ticker)
    exps = list(t.options)[:max(1, min(expirations, 4))]
    if not exps:
        return {"ticker": ticker.upper(), "error": "no listed options"}
    hist = t.history(period="5d", interval="1d", auto_adjust=True)
    price = _num(hist["Close"].iloc[-1]) if not hist.empty else None
    rows, cv, pv, coi, poi = [], 0.0, 0.0, 0.0, 0.0
    for e in exps:
        ch = t.option_chain(e)
        c, p = ch.calls, ch.puts
        c_vol, p_vol = float(c["volume"].fillna(0).sum()), float(p["volume"].fillna(0).sum())
        c_oi, p_oi = float(c["openInterest"].fillna(0).sum()), float(p["openInterest"].fillna(0).sum())
        cv, pv, coi, poi = cv + c_vol, pv + p_vol, coi + c_oi, poi + p_oi

        def atm_iv(df):
            if price is None or df.empty:
                return None
            row = df.iloc[(df["strike"] - price).abs().argsort()[:1]]
            return round(float(row["impliedVolatility"].iloc[0]) * 100, 1)

        rows.append({
            "expiration": e,
            "put_call_volume_ratio": round(p_vol / c_vol, 3) if c_vol else None,
            "put_call_oi_ratio": round(p_oi / c_oi, 3) if c_oi else None,
            "atm_call_iv_pct": atm_iv(c), "atm_put_iv_pct": atm_iv(p),
        })
    return {
        "ticker": ticker.upper(),
        "price": price,
        "put_call_volume_ratio": round(pv / cv, 3) if cv else None,
        "put_call_oi_ratio": round(poi / coi, 3) if coi else None,
        "by_expiration": rows,
        "how_to_read": "Below ~0.7 = traders leaning bullish (more calls); above ~1.0 = leaning bearish or hedging. "
                       "Put IV well above call IV = demand for downside protection.",
    }


async def get_options_sentiment(ticker: str, expirations: int = 2) -> dict[str, Any]:
    """How options traders are positioned on a stock (read-only; the agent doesn't trade
    options): put/call volume and open-interest ratios and at-the-money implied
    volatility (IV, the market's expected yearly move, in percent) for the nearest expirations.
    """
    return await asyncio.to_thread(_options_sync, ticker, expirations)


# ---------------------------------------------------------------- Short interest

async def get_short_interest(ticker: str) -> dict[str, Any]:
    """Short interest: shares sold short (bets on a fall) as a percent of tradable shares
    (float), days to cover (short shares / average daily volume), and the change from the
    prior month. High and rising short interest + rising price can fuel a short squeeze.
    """
    def run():
        info = yf.Ticker(ticker).info
        now, prior = _num(info.get("sharesShort")), _num(info.get("sharesShortPriorMonth"))
        pct = _num(info.get("shortPercentOfFloat"))
        return {
            "ticker": ticker.upper(),
            "short_pct_of_float": round(pct * 100, 2) if pct is not None else None,
            "days_to_cover": _num(info.get("shortRatio")),
            "shares_short": now,
            "shares_short_prior_month": prior,
            "change_pct_vs_prior_month": round((now / prior - 1) * 100, 1) if now and prior else None,
        }
    return await asyncio.to_thread(run)


# ---------------------------------------------------------------- Attention

async def _wiki_article(query: str) -> str | None:
    data = await http.get_json(WIKI_SEARCH, params={
        "action": "opensearch", "search": query, "limit": 1, "namespace": 0, "format": "json",
    }, ttl=86_400)
    titles = data[1] if isinstance(data, list) and len(data) > 1 else []
    return titles[0].replace(" ", "_") if titles else None


async def get_attention(company_name: str, days: int = 60) -> dict[str, Any]:
    """Public attention from daily English Wikipedia page views for the company.
    attention_ratio = average daily views over the last 7 days / average over the 30 days
    before that. Above ~1.5 = an attention spike (new people looking the company up).
    """
    article = await _wiki_article(company_name)
    if not article:
        return {"company": company_name, "error": "no Wikipedia article found"}
    end = dt.date.today() - dt.timedelta(days=1)
    start = end - dt.timedelta(days=max(40, min(days, 365)))
    url = WIKI_VIEWS.format(article=article, start=start.strftime("%Y%m%d"), end=end.strftime("%Y%m%d"))
    data = await http.get_json(url, ttl=3600)
    views = [it["views"] for it in data.get("items", [])]
    recent, before = views[-7:], views[-37:-7]
    r_avg = sum(recent) / len(recent) if recent else None
    b_avg = sum(before) / len(before) if before else None
    return {
        "company": company_name,
        "wikipedia_article": article,
        "avg_daily_views_last_7d": round(r_avg) if r_avg else None,
        "avg_daily_views_prior_30d": round(b_avg) if b_avg else None,
        "attention_ratio": round(r_avg / b_avg, 2) if r_avg and b_avg else None,
        "daily_views": [{"date": it["timestamp"][:8], "views": it["views"]} for it in data.get("items", [])][-30:],
    }


# ---------------------------------------------------------------- Intraday VWAP

def _vwap_sync(ticker: str, interval: str) -> dict[str, Any]:
    h = yf.Ticker(ticker).history(period="5d", interval=interval, prepost=False, auto_adjust=False)
    if h.empty:
        return {"ticker": ticker.upper(), "error": "no intraday data from Yahoo Finance"}
    idx = h.index.tz_convert("America/New_York") if h.index.tz is not None else h.index
    h = h.set_axis(idx)
    session = idx[-1].date()
    day = h[[d == session for d in idx.date]]
    day = day[day["Volume"] > 0]
    if day.empty:
        return {"ticker": ticker.upper(), "error": "no traded bars in the latest session"}
    typical = (day["High"] + day["Low"] + day["Close"]) / 3
    cum_vol = day["Volume"].cumsum()
    vwap_series = (typical * day["Volume"]).cumsum() / cum_vol
    price, vwap = float(day["Close"].iloc[-1]), float(vwap_series.iloc[-1])
    above = (day["Close"] > vwap_series).tolist()
    streak = 0
    for a in reversed(above):
        if not a:
            break
        streak += 1
    step = {"1m": 1, "2m": 2, "5m": 5, "15m": 15}[interval]
    last = idx[-1]
    return {
        "ticker": ticker.upper(),
        "session": str(session),
        "last_bar": last.isoformat(),
        "interval": interval,
        "bars": len(day),
        "price": round(price, 4),
        "vwap": round(vwap, 4),
        "above_vwap": price > vwap,
        "pct_from_vwap": round((price / vwap - 1) * 100, 3),
        "minutes_above_vwap": streak * step,
        "pct_of_session_above_vwap": round(sum(above) / len(above) * 100, 1),
        "note": "Yahoo intraday bars can lag by a few minutes; confirm the price with Robinhood's live quote before ordering.",
    }


async def get_intraday_vwap(ticker: str, interval: str = "1m") -> dict[str, Any]:
    """Today's VWAP (volume-weighted average price: the session's average price weighted by
    shares traded, in dollars) and whether the stock is holding above it. Used for day trades.

    Calculated from regular-session bars (9:30-16:00 ET) of the latest session:
    VWAP = sum(typical price x volume) / sum(volume), typical price = (high + low + close) / 3.
    interval: '1m' (default), '2m', '5m' or '15m'. minutes_above_vwap = how long the price has
    stayed above VWAP without a break, counting back from the latest bar.
    """
    if interval not in {"1m", "2m", "5m", "15m"}:
        interval = "1m"
    return await asyncio.to_thread(_vwap_sync, ticker, interval)


# ---------------------------------------------------------------- Proof of sentiment

def _price_sync(ticker: str) -> dict[str, Any]:
    t = yf.Ticker(ticker)
    h = t.history(period="6mo", interval="1d", auto_adjust=True)
    if h.empty or len(h) < 25:
        raise ValueError(f"not enough price history for {ticker}")
    close, vol = h["Close"], h["Volume"]
    last = float(close.iloc[-1])
    sma20 = float(close.tail(20).mean())
    sma50 = float(close.tail(50).mean()) if len(close) >= 50 else None
    prior_high_20 = float(close.iloc[-21:-1].max())
    avg_vol_20 = float(vol.iloc[-21:-1].mean())
    info = {}
    try:
        info = t.info
    except Exception:
        pass
    return {
        "price": round(last, 2), "sma20": round(sma20, 2), "sma50": round(sma50, 2) if sma50 else None,
        "prior_20d_high": round(prior_high_20, 2),
        "relative_volume": round(float(vol.iloc[-1]) / avg_vol_20, 2) if avg_vol_20 else None,
        "sector": info.get("sector"), "name": info.get("longName") or info.get("shortName"),
    }


def _sector_trend_sync(etf: str) -> dict[str, Any]:
    h = yf.Ticker(etf).history(period="3mo", interval="1d", auto_adjust=True)["Close"]
    return {"etf": etf, "above_20d_avg": bool(h.iloc[-1] > h.tail(20).mean()),
            "return_1m_pct": round((h.iloc[-1] / h.iloc[-22] - 1) * 100, 2) if len(h) > 22 else None}


async def _safe(coro) -> Any:
    try:
        return await coro
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


async def proof_of_sentiment(
    ticker: str,
    style: str = "swing",
    company_name: str | None = None,
    days: int = 7,
) -> dict[str, Any]:
    """Run the Agentic Trader's proof-of-sentiment test on one stock and show the evidence.

    Checks (style 'swing' or 'day' sets the volume bar: 1.5x swing, 2x day):
      1. price (required): above the 20-day average AND at/above the prior 20-day high;
         for style 'day' also above today's VWAP (fails if VWAP can't be calculated)
      2. volume (required): relative volume = today's volume / 20-day average
      3. catalyst: newswire press releases or 8-K filings in the window (the agent must
         still read them: 'candidate' means found, not verified)
      4. sentiment shift: at least 2 of analyst net upgrades > 0, EPS estimates raised,
         StockTwits bull ratio >= 0.6, Wikipedia attention spike >= 1.5, FinBERT headline
         score >= 0.1 (local), GDELT tone > 0 (optional: GDELT is often rate-limited)
      5. sector: the stock's sector ETF is above its 20-day average
    Proven = checks 1 and 2 pass, plus at least 2 of checks 3-5.
    """
    price = await asyncio.to_thread(_price_sync, ticker)
    name = company_name or price.get("name") or ticker
    etf = market_mood.SECTOR_ETFS.get(price.get("sector") or "")

    async def headline_sentiment():
        heads = await news.get_stock_news(ticker, name, days, max_items=40)
        titles = [i["title"] for i in heads["items"]]
        if not titles:
            return {"error": "no on-topic headlines"}
        scored = await sentiment.score_sentiment(titles)
        return scored["summary"]

    analysts, twits, attention, tone, releases, filings, sector, heads = await asyncio.gather(
        _safe(get_analyst_sentiment(ticker, 30)),
        _safe(get_stocktwits(ticker)),
        _safe(get_attention(name)),
        _safe(news.gdelt_tone(f'"{name}"', days)),
        _safe(news.get_press_releases(name, days)),
        _safe(sec.get_sec_filings(ticker, ["8-K"], days)),
        _safe(asyncio.to_thread(_sector_trend_sync, etf)) if etf else asyncio.sleep(0, {"error": "unknown sector"}),
        _safe(headline_sentiment()),
    )

    vol_bar = 2.0 if style == "day" else 1.5
    c1 = price["price"] > price["sma20"] and price["price"] >= price["prior_20d_high"]
    vwap = None
    if style == "day":
        vwap = await _safe(get_intraday_vwap(ticker))
        c1 = c1 and bool(vwap.get("above_vwap")) if "error" not in vwap else False
    rv = price["relative_volume"] or 0
    c2 = rv >= vol_bar

    pr_items = releases.get("items", []) if isinstance(releases, dict) else []
    f_items = filings.get("filings", []) if isinstance(filings, dict) else []
    c3 = bool(pr_items or f_items)

    signals = {}
    if "error" not in analysts:
        net = (analysts.get("upgrades") or 0) - (analysts.get("downgrades") or 0)
        signals["analyst_net_upgrades_30d"] = (net, net > 0)
        rev = (analysts.get("eps_revisions") or {}).get("0q") or (analysts.get("eps_revisions") or {}).get("0y") or {}
        up, down = rev.get("upLast30days") or 0, rev.get("downLast30days") or 0
        signals["eps_estimates_up_vs_down_30d"] = (f"{int(up)} up / {int(down)} down", up > down)
    if "error" not in twits and twits.get("bull_ratio") is not None:
        signals["stocktwits_bull_ratio"] = (twits["bull_ratio"], twits["bull_ratio"] >= 0.6)
    if "error" not in attention and attention.get("attention_ratio") is not None:
        signals["wikipedia_attention_ratio"] = (attention["attention_ratio"], attention["attention_ratio"] >= 1.5)
    if "error" not in heads and heads.get("mean_net") is not None:
        signals["finbert_headline_net"] = (heads["mean_net"], heads["mean_net"] >= 0.1)
    if "error" not in tone and tone.get("average_tone") is not None:
        signals["gdelt_news_tone"] = (tone["average_tone"], tone["average_tone"] > 0)
    c4 = sum(1 for _, ok in signals.values() if ok) >= 2

    c5 = bool(sector.get("above_20d_avg")) if isinstance(sector, dict) and "error" not in sector else False

    optional_passed = sum([c3, c4, c5])
    proven = c1 and c2 and optional_passed >= 2
    return {
        "ticker": ticker.upper(), "name": name, "style": style,
        "verdict": "PROVEN" if proven else "NOT PROVEN",
        "score": f"{sum([c1, c2, c3, c4, c5])}/5",
        "checks": {
            "1_price": {"pass": c1, "price": price["price"], "sma20": price["sma20"], "prior_20d_high": price["prior_20d_high"],
                        **({"vwap": vwap.get("vwap"), "above_vwap": vwap.get("above_vwap"),
                            "minutes_above_vwap": vwap.get("minutes_above_vwap")} if vwap and "error" not in vwap else {}),
                        **({"vwap_error": vwap["error"]} if vwap and "error" in vwap else {})},
            "2_volume": {"pass": c2, "relative_volume": rv, "required": vol_bar},
            "3_catalyst": {"pass": c3, "status": "candidate - agent must read the source" if c3 else "none found",
                           "press_releases": pr_items[:5],
                           "8k_filings": [{"filed": f["filed"], "items": f["items"], "url": f["url"]} for f in f_items[:5]]},
            "4_sentiment_shift": {"pass": c4, "signals": {k: {"value": v, "pass": ok} for k, (v, ok) in signals.items()},
                                  "required": "at least 2 signals passing"},
            "5_sector": {"pass": c5, "sector": price.get("sector"), **(sector if isinstance(sector, dict) else {})},
        },
        "errors": {k: v["error"] for k, v in {"analysts": analysts, "stocktwits": twits, "attention": attention,
                                              "gdelt": tone, "press_releases": releases, "sec": filings,
                                              "sector": sector, "headline_sentiment": heads}.items()
                   if isinstance(v, dict) and "error" in v},
    }
