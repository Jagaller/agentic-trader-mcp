import datetime as dt
import json
import os
import sqlite3
import time

from fastmcp import Client

from agentic_trader_mcp import config, history, retention
from agentic_trader_mcp.server import build_server


def _fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "OPENBB_DATA_DIR", tmp_path / "OpenBBUserData")
    monkeypatch.setattr(config, "SENTIMENT_DB", tmp_path / "data" / "sentiment_history.db")
    (tmp_path / "data").mkdir()


def _maverick_db(path, dates):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE md_price_bars (id INTEGER PRIMARY KEY, stock_id INT, date TEXT, close REAL)")
    conn.execute("CREATE TABLE scr_results (id INTEGER PRIMARY KEY, date_analyzed TEXT)")
    conn.executemany("INSERT INTO md_price_bars (stock_id, date, close) VALUES (1, ?, 1.0)", [(d,) for d in dates])
    conn.executemany("INSERT INTO scr_results (date_analyzed) VALUES (?)", [(d,) for d in dates])
    conn.commit()
    conn.close()


def test_history_record_and_query(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    history.record("stocktwits", "nvda", {"bull_ratio": 0.7})
    history.record("stocktwits", "nvda", {"bull_ratio": 0.8})   # same day: replaced, not duplicated
    history.record("fear_greed", None, {"score": 40})
    import asyncio
    out = asyncio.run(history.get_sentiment_history(ticker="NVDA"))
    assert len(out["rows"]) == 1 and out["rows"][0]["bull_ratio"] == 0.8
    market = asyncio.run(history.get_sentiment_history(ticker="", kind="fear_greed"))
    assert market["rows"][0]["score"] == 40


async def test_tool_results_are_recorded(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    calls = []

    @history.recorded("stocktwits", lambda r: {"bull_ratio": r["bull_ratio"]})
    async def fake(ticker: str):
        calls.append(ticker)
        return {"bull_ratio": 0.65}

    await fake("aapl")
    out = await history.get_sentiment_history(ticker="AAPL")
    assert out["rows"][0]["bull_ratio"] == 0.65


def test_age_limits(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    today = dt.date.today()
    old = (today - dt.timedelta(days=11 * 365)).isoformat()
    recent = (today - dt.timedelta(days=30)).isoformat()
    _maverick_db(config.DATA_DIR / "maverick.db", [old, recent])
    cache = config.OPENBB_DATA_DIR / "cache"
    cache.mkdir(parents=True)
    stale, fresh = cache / "stale.json", cache / "fresh.json"
    stale.write_text("x"), fresh.write_text("x")
    t = time.time() - 30 * 86400
    os.utime(stale, (t, t))
    with sqlite3.connect(config.SENTIMENT_DB) as c:
        c.executescript(history.SCHEMA)
        c.execute("INSERT INTO readings VALUES (?, 'A', 'proof', 'x', '{}')", ((today - dt.timedelta(days=800)).isoformat(),))
        c.execute("INSERT INTO readings VALUES (?, 'A', 'proof', 'x', '{}')", (today.isoformat(),))

    out = retention.run_cleanup()
    assert out["price_rows_removed"] == 2           # 1 old price bar + 1 old screen result
    assert not stale.exists() and fresh.exists()
    assert out["sentiment_rows_removed"] == 1
    with sqlite3.connect(config.DATA_DIR / "maverick.db") as c:
        assert [r[0] for r in c.execute("SELECT date FROM md_price_bars")] == [recent]


def test_size_cap_sacrifices_cache_before_sentiment(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "STORAGE_CAP_GB", 0.5 / 1024)   # 0.5 MB cap
    cache = config.OPENBB_DATA_DIR / "cache"
    cache.mkdir(parents=True)
    for i in range(4):
        (cache / f"f{i}.bin").write_bytes(os.urandom(300_000))
    history.record("fear_greed", None, {"score": 50})
    retention.run_cleanup()
    assert retention.total_bytes() <= 0.5 * 1024**2
    import asyncio
    assert asyncio.run(history.get_sentiment_history(ticker=""))["rows"]   # history survived


async def test_new_tools_listed_and_storage_report(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    async with Client(build_server({}, maintenance=False)) as c:
        names = {t.name for t in await c.list_tools()}
        assert {"get_sentiment_history", "storage_report"} <= names
        rep = (await c.call_tool("storage_report", {})).data
    assert rep["cap_gb"] == config.STORAGE_CAP_GB and "sentiment_history" in rep["stores_mb"]


async def test_maintenance_runs_cleanup_on_start(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "DAILY_SNAPSHOT", False)
    retention.LAST_RUN.clear()
    import asyncio
    async with Client(build_server({}, maintenance=True)) as c:
        for _ in range(50):
            if retention.LAST_RUN:
                break
            await asyncio.sleep(0.05)
    assert retention.LAST_RUN.get("ran_at")


def test_maverick_files_pinned_to_data_dir():
    env = config.SUBSERVERS["maverick"]["env"]
    assert env["CACHE_SQLITE_PATH"].endswith("maverick_cache.db")
    assert "maverick.db" in env["DATABASE_URL"]


async def test_recording_through_mcp(tmp_path, monkeypatch):
    import httpx, respx
    from agentic_trader_mcp import http
    _fresh(tmp_path, monkeypatch)
    http._cache.clear()
    payload = {"symbol": {"watchlist_count": 9}, "messages": [
        {"body": "up", "created_at": "2026-12-20T10:00:00Z", "entities": {"sentiment": {"basic": "Bullish"}}}]}
    with respx.mock:
        respx.get("https://api.stocktwits.com/api/2/streams/symbol/MSFT.json").mock(return_value=httpx.Response(200, json=payload))
        async with Client(build_server({}, maintenance=False)) as c:
            tool = next(t for t in await c.list_tools() if t.name == "get_stocktwits")
            assert "ticker" in tool.inputSchema["properties"]          # signature survived the wrapper
            await c.call_tool("get_stocktwits", {"ticker": "msft"})
            rows = (await c.call_tool("get_sentiment_history", {"ticker": "MSFT"})).data["rows"]
    assert rows[0]["kind"] == "stocktwits" and rows[0]["bull_ratio"] == 1.0


def test_nothing_defaults_to_the_home_folder():
    """Regression guard: every place the server or its bundled servers write must be
    inside the project (FinBERT in ~/.lmstudio and the shared uv package cache are the
    only intended exceptions)."""
    from pathlib import Path
    import yfinance.cache as yc
    home = config.REAL_HOME
    for name, spec in config.SUBSERVERS.items():
        assert spec["env"]["HOME"] == str(config.SANDBOX_HOME), name
        assert Path(spec["env"]["HOME"]).is_relative_to(config.DATA_DIR)
    assert Path(config.SUBSERVERS["maverick"]["env"]["CACHE_SQLITE_PATH"]).is_relative_to(config.DATA_DIR)
    assert config.SUBSERVERS["openbb"]["env"]["OPENBB_CONFIG"] == str(config.OPENBB_CONFIG_FILE)
    import agentic_trader_mcp.tools  # noqa: F401  (sets the yfinance cache location)
    assert Path(yc._TzDBManager.get_location()).is_relative_to(config.DATA_DIR)
    assert Path(yc._CookieDBManager.get_location()).is_relative_to(config.DATA_DIR)
    for var in ("HF_HOME", "TORCH_HOME"):
        assert Path(os.environ[var]).is_relative_to(config.DATA_DIR), var
    for p in (config.DATA_DIR, config.OPENBB_DATA_DIR, config.SENTIMENT_DB, config.OPENBB_CONFIG_FILE):
        assert not (Path(p).is_relative_to(home) and not Path(p).is_relative_to(config.PROJECT_DIR)
                    and "atm-test-" not in str(p)), p
