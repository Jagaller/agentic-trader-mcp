import httpx
import respx

from agentic_trader_mcp import http
from agentic_trader_mcp.tools import news, screen, sec, sentiment

FORM4 = """<?xml version="1.0"?>
<ownershipDocument>
  <reportingOwner>
    <reportingOwnerId><rptOwnerName>DOE JANE</rptOwnerName></reportingOwnerId>
    <reportingOwnerRelationship><isOfficer>1</isOfficer><officerTitle>CFO</officerTitle></reportingOwnerRelationship>
  </reportingOwner>
  <nonDerivativeTable>
    <nonDerivativeTransaction>
      <transactionDate><value>2026-12-01</value></transactionDate>
      <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>1000</value></transactionShares>
        <transactionPricePerShare><value>25.5</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
    </nonDerivativeTransaction>
  </nonDerivativeTable>
</ownershipDocument>"""

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Acme beats estimates - Reuters</title><link>https://a/1</link><pubDate>Fri, 18 Dec 2026 15:00:00 GMT</pubDate></item>
<item><title>Acme beats estimates - Yahoo</title><link>https://a/2</link><pubDate>Fri, 18 Dec 2026 14:00:00 GMT</pubDate></item>
<item><title>Acme raises guidance</title><link>https://a/3</link><pubDate>Sat, 19 Dec 2026 09:00:00 GMT</pubDate></item>
</channel></rss>"""


def test_parse_form4():
    p = sec.parse_form4(FORM4)
    assert p["insider"] == "DOE JANE" and p["role"] == "CFO"
    tx = p["transactions"][0]
    assert tx["code"] == "P" and tx["meaning"] == "open-market buy" and tx["value"] == 25500


def test_screen_row_derived_fields():
    r = screen._row({"symbol": "ACME", "regularMarketPrice": 50.0, "averageDailyVolume3Month": 1_000_000,
                     "regularMarketVolume": 3_000_000, "fiftyTwoWeekHigh": 55.0})
    assert r["avg_dollar_volume"] == 50_000_000
    assert r["relative_volume"] == 3.0
    assert r["pct_below_52w_high"] == 9.09


def test_screen_query_builds():
    q = screen.build_query(5, 300_000, 4, None, 20, None, None, "Technology")
    d = q.to_dict()
    assert d["operator"].lower() == "and" and len(d["operands"]) == 7


@respx.mock
async def test_stock_news_merges_and_dedupes():
    http._cache.clear()
    respx.get(url__regex=r"https://feeds\.finance\.yahoo\.com/.*").mock(return_value=httpx.Response(200, text=RSS))
    respx.get(url__regex=r"https://news\.google\.com/.*").mock(return_value=httpx.Response(500))
    out = await news.get_stock_news("ACME", days=3)
    titles = [i["title"] for i in out["items"]]
    assert titles[0] == "Acme raises guidance"  # newest first
    assert len(titles) == 2                      # duplicate headline from another outlet removed
    assert "google_news" in out["feed_errors"]    # a failing feed is reported, not fatal


@respx.mock
async def test_sec_requires_user_agent(monkeypatch):
    monkeypatch.setattr("agentic_trader_mcp.config.SEC_USER_AGENT", "")
    try:
        await sec.get_sec_filings("ACME")
    except http.SecNotConfigured:
        return
    raise AssertionError("expected SecNotConfigured")


def test_sentiment_summary():
    s = sentiment.summarize([
        {"label": "positive", "net": 0.8}, {"label": "negative", "net": -0.6}, {"label": "neutral", "net": 0.0},
        {"label": "positive", "net": 0.4},
    ])
    assert s["count"] == 4 and s["pct_positive"] == 50.0 and s["mean_net"] == 0.15


def test_empty_price_download_gives_clear_error(monkeypatch):
    import pandas as pd
    from agentic_trader_mcp.tools import market_mood
    monkeypatch.setattr(market_mood.yf, "download", lambda *a, **k: pd.DataFrame())
    try:
        market_mood._last_closes(["^VIX"])
    except RuntimeError as exc:
        assert "no price data" in str(exc)
        return
    raise AssertionError("expected RuntimeError")


def test_smoke_warnings_find_nested_errors():
    import importlib.util, pathlib
    spec = importlib.util.spec_from_file_location("smoke", pathlib.Path(__file__).parents[1] / "scripts" / "smoke_test.py")
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    assert smoke.warnings_in({"results": [{"ticker": "A", "error": "x"}]})
    assert smoke.warnings_in({"rating_changes_error": "blocked"})
    assert not smoke.warnings_in({"feed_errors": {}, "items": [1]})


def test_contact_email_only_sent_to_sec(monkeypatch):
    import importlib
    monkeypatch.setenv("SEC_USER_AGENT", "Jane Doe jane@example.com")
    monkeypatch.delenv("ATM_HTTP_USER_AGENT", raising=False)
    from agentic_trader_mcp import config
    cfg = importlib.reload(config)
    assert "jane@example.com" not in cfg.HTTP_USER_AGENT
    assert cfg.SEC_USER_AGENT == "Jane Doe jane@example.com"
    monkeypatch.delenv("SEC_USER_AGENT")
    importlib.reload(config)


@respx.mock
async def test_gdelt_spacing_shared_and_429_retried(monkeypatch):
    import time as _t
    http._cache.clear()
    monkeypatch.setattr(news, "GDELT_GAP", 0.3)
    stamps = []
    replies = iter([httpx.Response(429), httpx.Response(200, json={"timeline": [{"data": [{"date": "d", "value": 1.5}]}]}),
                    httpx.Response(200, json={"timeline": [{"data": [{"date": "d", "value": -2.0}]}]})])

    def handler(request):
        stamps.append(_t.monotonic())
        return next(replies)

    respx.get(url__startswith=news.GDELT_DOC).mock(side_effect=handler)
    import asyncio
    a, b = await asyncio.gather(news._gdelt("timelinetone", '"Acme"', "7d"), news._gdelt("timelinetone", '"Other"', "7d"))
    tones = {news._tone_stats(news._series(x))[0] for x in (a, b)}
    assert tones == {1.5, -2.0}                                         # 429 was retried, both succeeded
    gaps = [y - x for x, y in zip(stamps, stamps[1:])]
    assert all(g >= 0.28 for g in gaps)                                # every request spaced, across tools


def test_name_key_and_relevance():
    assert news.name_key("Apple Inc.") == "Apple"
    assert news.name_key("NVIDIA Corporation") == "NVIDIA"
    assert news.name_key("Alphabet Inc. Class A") == "Alphabet"
    assert news.is_relevant({"title": "Apple raises dividend"}, "AAPL", "Apple Inc.")
    assert news.is_relevant({"title": "Why $AAPL is moving"}, "AAPL", None)
    assert not news.is_relevant({"title": "Kidney Week - American Society of Nephrology"}, None, "Apple")
    assert not news.is_relevant({"title": "Americans feel better than any time since February"}, "AAPL", "Apple Inc.")
    assert not news.is_relevant({"title": "Pineapple prices jump"}, None, "Apple")


@respx.mock
async def test_press_releases_drop_off_topic():
    http._cache.clear()
    rss = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Kidney Week - American Society of Nephrology</title><link>https://x/1</link></item>
<item><title>Apple announces new data center in Texas</title><link>https://x/2</link></item>
</channel></rss>"""
    respx.get(url__regex=r"https://news\.google\.com/.*").mock(return_value=httpx.Response(200, text=rss))
    out = await news.get_press_releases("Apple Inc.")
    assert [i["title"] for i in out["items"]] == ["Apple announces new data center in Texas"]
    assert out["off_topic_dropped"] == 1


@respx.mock
async def test_gdelt_tone_does_not_retry(monkeypatch):
    http._cache.clear()
    monkeypatch.setattr(news, "GDELT_GAP", 0.01)
    route = respx.get(url__startswith=news.GDELT_DOC).mock(return_value=httpx.Response(429))
    out = await news.gdelt_tone('"Acme"', 7)
    assert route.call_count == 1 and out["average_tone"] is None and out["errors"]


def test_fed_feeds_updated():
    assert "fed_monetary_policy" in news.MARKET_FEEDS and "federal_reserve" not in news.MARKET_FEEDS


def test_sector_rotation_survives_missing_etf(monkeypatch):
    import asyncio
    import numpy as np
    import pandas as pd
    from agentic_trader_mcp.tools import market_mood
    idx = pd.date_range("2026-06-01", periods=120, freq="B")
    cols = list(market_mood.SECTOR_ETFS.values()) + ["SPY"]
    data = pd.DataFrame({c: np.linspace(100, 110, 120) for c in cols}, index=idx)
    data["XLK"] = np.nan
    monkeypatch.setattr(market_mood, "_last_closes", lambda t, p="6mo": data)
    out = asyncio.run(market_mood.get_sector_rotation())
    assert out["missing"] == ["XLK"] and "XLK" in out["errors"]
    assert len(out["sectors_ranked_by_1m"]) == 10


@respx.mock
async def test_press_release_must_lead_with_name():
    http._cache.clear()
    rss = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Running x86 Windows Apps on Apple Silicon Mac (2026): What Mac Users Should Know</title><link>https://x/1</link></item>
<item><title>Apple Announces Record Services Revenue</title><link>https://x/2</link></item>
</channel></rss>"""
    respx.get(url__regex=r"https://news\.google\.com/.*").mock(return_value=httpx.Response(200, text=rss))
    out = await news.get_press_releases("Apple")
    assert [i["title"] for i in out["items"]] == ["Apple Announces Record Services Revenue"]
