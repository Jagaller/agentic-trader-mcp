import httpx
import respx

from agentic_trader_mcp import http
from agentic_trader_mcp.tools import market_mood, stock_sentiment as ss

TWITS = {
    "symbol": {"symbol": "ACME", "watchlist_count": 1234},
    "messages": [
        {"body": "to the moon", "created_at": "2026-12-20T10:00:00Z", "entities": {"sentiment": {"basic": "Bullish"}}},
        {"body": "breakout", "created_at": "2026-12-20T11:00:00Z", "entities": {"sentiment": {"basic": "Bullish"}}},
        {"body": "overvalued", "created_at": "2026-12-20T12:00:00Z", "entities": {"sentiment": {"basic": "Bearish"}}},
        {"body": "watching", "created_at": "2026-12-20T12:00:00Z", "entities": {"sentiment": None}},
    ],
}

FG = {
    "fear_and_greed": {"score": 40.43, "rating": "fear", "timestamp": "2026-12-18T23:59:51+00:00",
                       "previous_close": 32.0, "previous_1_week": 27.8, "previous_1_month": 29.9, "previous_1_year": 42.4},
    "put_call_options": {"score": 28.4, "rating": "fear", "data": []},
    "market_momentum_sp500": {"score": 14, "rating": "extreme fear", "data": []},
}


@respx.mock
async def test_stocktwits_counts_tags():
    http._cache.clear()
    respx.get("https://api.stocktwits.com/api/2/streams/symbol/ACME.json").mock(return_value=httpx.Response(200, json=TWITS))
    out = await ss.get_stocktwits("acme")
    assert (out["bullish_tagged"], out["bearish_tagged"]) == (2, 1)
    assert out["bull_ratio"] == 0.667
    assert out["posts_per_hour"] == 2.0  # 4 posts over 2 hours
    assert out["watchlist_count"] == 1234


@respx.mock
async def test_fear_greed_parses():
    http._cache.clear()
    respx.get(market_mood.FEAR_GREED_URL).mock(return_value=httpx.Response(200, json=FG))
    out = await market_mood.get_fear_greed()
    assert out["score"] == 40.4 and out["rating"] == "fear"
    assert out["components"]["put_call_options"]["score"] == 28.4


@respx.mock
async def test_attention_ratio():
    http._cache.clear()
    respx.get(url__startswith=ss.WIKI_SEARCH).mock(return_value=httpx.Response(200, json=["Acme", ["Acme Corp"], [], []]))
    items = [{"timestamp": f"202611{d:02d}00", "views": 100} for d in range(1, 31)] + \
            [{"timestamp": f"202612{d:02d}00", "views": 300} for d in range(1, 8)]
    respx.get(url__regex=r"https://wikimedia\.org/api/rest_v1/metrics/pageviews/.*Acme_Corp.*").mock(
        return_value=httpx.Response(200, json={"items": items}))
    out = await ss.get_attention("Acme")
    assert out["wikipedia_article"] == "Acme_Corp"
    assert out["attention_ratio"] == 3.0


async def test_proof_of_sentiment_proven(monkeypatch):
    monkeypatch.setattr(ss, "_price_sync", lambda t: {
        "price": 110.0, "sma20": 100.0, "sma50": 95.0, "prior_20d_high": 108.0,
        "relative_volume": 2.4, "sector": "Technology", "name": "Acme Corp"})
    monkeypatch.setattr(ss, "_sector_trend_sync", lambda etf: {"etf": etf, "above_20d_avg": True, "return_1m_pct": 3.0})

    async def analysts(t, d):
        return {"upgrades": 3, "downgrades": 0, "eps_revisions": {"0q": {"upLast30days": 5, "downLast30days": 1}}}

    async def twits(t):
        return {"bull_ratio": 0.4}

    async def attention(n):
        return {"error": "offline"}

    async def tone(q, d):
        return {"average_tone": -0.5}

    async def releases(n, d):
        return {"items": [{"title": "Acme wins contract"}]}

    async def filings(t, f, d):
        return {"filings": []}

    monkeypatch.setattr(ss, "get_analyst_sentiment", analysts)
    monkeypatch.setattr(ss, "get_stocktwits", twits)
    monkeypatch.setattr(ss, "get_attention", attention)
    monkeypatch.setattr(ss.news, "gdelt_tone", tone)
    monkeypatch.setattr(ss.news, "get_press_releases", releases)
    monkeypatch.setattr(ss.sec, "get_sec_filings", filings)

    async def heads(t, n, d, max_items=40):
        return {"items": [{"title": "Acme wins contract"}]}

    async def scored(texts):
        return {"summary": {"count": 1, "mean_net": 0.5}}

    monkeypatch.setattr(ss.news, "get_stock_news", heads)
    monkeypatch.setattr(ss.sentiment, "score_sentiment", scored)

    async def above(t, interval="1m"):
        return {"vwap": 105.0, "above_vwap": True, "minutes_above_vwap": 30}

    monkeypatch.setattr(ss, "get_intraday_vwap", above)

    out = await ss.proof_of_sentiment("ACME", style="day")
    c = out["checks"]
    assert c["1_price"]["pass"] and c["2_volume"]["pass"]
    assert c["3_catalyst"]["pass"] and c["3_catalyst"]["status"].startswith("candidate")
    assert c["4_sentiment_shift"]["pass"]          # analyst upgrades + EPS revisions + FinBERT
    assert c["4_sentiment_shift"]["signals"]["finbert_headline_net"]["pass"]
    assert c["5_sector"]["pass"]
    assert out["verdict"] == "PROVEN" and out["score"] == "5/5"
    assert "attention" in out["errors"]


async def test_proof_fails_without_volume(monkeypatch):
    monkeypatch.setattr(ss, "_price_sync", lambda t: {
        "price": 110.0, "sma20": 100.0, "sma50": 95.0, "prior_20d_high": 108.0,
        "relative_volume": 1.2, "sector": None, "name": "Acme"})

    async def err(*a, **k):
        return {"error": "x"}

    for name in ("get_analyst_sentiment", "get_stocktwits", "get_attention"):
        monkeypatch.setattr(ss, name, err)
    monkeypatch.setattr(ss.news, "gdelt_tone", err)
    monkeypatch.setattr(ss.news, "get_press_releases", err)
    monkeypatch.setattr(ss.sec, "get_sec_filings", err)
    monkeypatch.setattr(ss.news, "get_stock_news", err)
    out = await ss.proof_of_sentiment("ACME")
    assert out["verdict"] == "NOT PROVEN" and not out["checks"]["2_volume"]["pass"]


def test_finbert_downloads_once_into_folder(tmp_path, monkeypatch):
    import sys, types
    from agentic_trader_mcp.tools import sentiment
    calls = []

    def fake_download(repo_id, local_dir, allow_patterns):
        calls.append((repo_id, local_dir))
        (tmp_path / "config.json").write_text("{}")

    monkeypatch.setitem(sys.modules, "huggingface_hub", types.SimpleNamespace(snapshot_download=fake_download))
    assert sentiment.ensure_model(tmp_path) == tmp_path
    assert sentiment.ensure_model(tmp_path) == tmp_path      # second call: already there
    assert calls == [("ProsusAI/finbert", str(tmp_path))]    # downloaded exactly once


def test_default_finbert_folder_is_lmstudio():
    from agentic_trader_mcp import config
    assert str(config.FINBERT_DIR).endswith(".lmstudio/models/ProsusAI/finbert")


def _bars(closes, vols, start="2026-12-18 09:30"):
    import pandas as pd
    idx = pd.date_range(start, periods=len(closes), freq="1min", tz="America/New_York")
    return pd.DataFrame({"Open": closes, "High": closes, "Low": closes, "Close": closes, "Volume": vols}, index=idx)


def test_vwap_math_and_streak(monkeypatch):
    import asyncio, pandas as pd
    prev = _bars([50.0] * 3, [100] * 3, start="2026-12-17 15:57")      # older session must be ignored
    today = _bars([10.0, 12.0, 11.0, 13.0, 14.0], [100, 100, 200, 100, 100])
    df = pd.concat([prev, today])

    class T:
        def __init__(self, t): pass
        def history(self, **k): return df

    monkeypatch.setattr(ss.yf, "Ticker", T)
    out = asyncio.run(ss.get_intraday_vwap("acme"))
    # VWAP = (10*100 + 12*100 + 11*200 + 13*100 + 14*100) / 600 = 11.8333
    assert out["session"] == "2026-12-18" and out["bars"] == 5
    assert out["vwap"] == 11.8333 and out["above_vwap"] is True
    assert out["minutes_above_vwap"] == 2          # 13 and 14 above; 11 was below
    assert out["pct_of_session_above_vwap"] == 60.0  # 12, 13, 14 of 5 bars


async def test_day_proof_requires_vwap(monkeypatch):
    monkeypatch.setattr(ss, "_price_sync", lambda t: {
        "price": 110.0, "sma20": 100.0, "sma50": 95.0, "prior_20d_high": 108.0,
        "relative_volume": 3.0, "sector": None, "name": "Acme"})

    async def err(*a, **k):
        return {"error": "x"}

    for name in ("get_analyst_sentiment", "get_stocktwits", "get_attention"):
        monkeypatch.setattr(ss, name, err)
    for name in ("gdelt_tone", "get_press_releases", "get_stock_news"):
        monkeypatch.setattr(ss.news, name, err)
    monkeypatch.setattr(ss.sec, "get_sec_filings", err)

    async def below(t, interval="1m"):
        return {"vwap": 112.0, "above_vwap": False, "minutes_above_vwap": 0}

    monkeypatch.setattr(ss, "get_intraday_vwap", below)
    out = await ss.proof_of_sentiment("ACME", style="day")
    assert not out["checks"]["1_price"]["pass"] and out["checks"]["1_price"]["vwap"] == 112.0
    swing = await ss.proof_of_sentiment("ACME", style="swing")
    assert swing["checks"]["1_price"]["pass"] and "vwap" not in swing["checks"]["1_price"]
