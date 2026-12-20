"""Live check of every tool, run on the computer that will host the server.

    python scripts/smoke_test.py            # everything (takes a few minutes)
    python scripts/smoke_test.py --quick    # skip the slow bundled-server checks

Each tool is called with real inputs through the same MCP interface Hermes uses.
A tool passes when it returns data without an error; feeds that partly fail are
shown as WARN with the reason. Exit code 0 = no FAIL.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time

from fastmcp import Client

from agentic_trader_mcp.server import build_server

T, NAME = "AAPL", "Apple Inc."

NATIVE_CASES = [
    ("health_check", {}),
    ("get_fear_greed", {}),
    ("get_volatility_structure", {}),
    ("get_sector_rotation", {}),
    ("screen_market", {"min_change_pct_today": 2, "max_results": 50}),
    ("run_predefined_screen", {"name": "day_gainers", "count": 10}),
    ("get_stocktwits_trending", {}),
    ("get_stocktwits", {"ticker": T}),
    ("get_analyst_sentiment", {"ticker": T}),
    ("get_options_sentiment", {"ticker": T}),
    ("get_short_interest", {"ticker": T}),
    ("get_attention", {"company_name": NAME}),
    ("get_intraday_vwap", {"ticker": T}),
    ("get_earnings_calendar", {"days_ahead": 7}),
    ("get_next_earnings", {"tickers": [T, "MSFT"]}),
    ("get_economic_calendar", {"days_ahead": 7}),
    ("get_sec_filings", {"ticker": T, "days": 120}),
    ("get_insider_trades", {"ticker": T, "days": 120, "limit": 5}),
    ("get_latest_market_filings", {"form": "8-K", "count": 20}),
    ("get_stock_news", {"ticker": T, "company_name": "Apple"}),
    ("get_press_releases", {"query": "Apple", "days": 14}),
    ("get_market_news", {}),
    ("get_news_tone", {"query": '"Apple"', "days": 7, "max_articles": 5}),
    ("search_hacker_news", {"query": "Apple"}),
    ("score_sentiment", {"texts": ["Apple beats earnings and raises guidance", "Apple shares plunge on weak iPhone demand"]}),
    ("sentiment_snapshot", {"ticker": T, "company_name": "Apple"}),
    ("proof_of_sentiment", {"ticker": T, "style": "swing"}),
    ("proof_of_sentiment", {"ticker": T, "style": "day"}),
    ("get_sentiment_history", {"days": 7}),
    ("storage_report", {}),
]

BUNDLED_CASES = [
    ("maverick_market_data_get_quote", {"ticker": T}),
    ("maverick_technical_get_rsi_analysis", {"ticker": T}),
    ("openbb_nasdaq_equity_quote", {"symbol": T}),
    ("openbb_nasdaq_equity_estimates_consensus", {"symbol": T}),
    ("openbb_finra_equity_shorts_short_interest", {"symbol": T}),
]

WARN_KEYS = ("feed_errors", "errors", "error")


def warnings_in(data, path: str = "") -> list[str]:
    """Find every error reported inside a result: keys named error/errors/feed_errors
    or ending in _error, at any depth (including per-ticker results in lists)."""
    found: list[str] = []
    if isinstance(data, dict):
        for k, v in data.items():
            here = f"{path}{k}"
            if k in WARN_KEYS or k.endswith("_error"):
                if isinstance(v, dict):
                    v = {kk: vv for kk, vv in v.items() if vv}
                if v:
                    found.append(f"{here}: {json.dumps(v, default=str)[:160]}")
            elif isinstance(v, (dict, list)):
                found.extend(warnings_in(v, here + "."))
    elif isinstance(data, list):
        for i, item in enumerate(data[:50]):
            found.extend(warnings_in(item, f"{path}[{i}]."))
    return found


async def run(quick: bool) -> int:
    cases = NATIVE_CASES + ([] if quick else BUNDLED_CASES)
    fails = 0
    async with Client(build_server(), timeout=900) as c:
        available = {t.name for t in await c.list_tools()}
        print(f"{len(available)} tools available\n")
        for name, args in cases:
            if name not in available:
                print(f"FAIL  {name:42s} not listed (bundled server not running?)")
                fails += 1
                continue
            t0 = time.monotonic()
            try:
                res = await c.call_tool(name, args)
                data = res.data if res.data is not None else (res.content[0].text if res.content else None)
                secs = time.monotonic() - t0
                warns = warnings_in(data)
                if name == "health_check":
                    warns += [f"{n}: {v['status']}" for n, v in data["bundled_servers"].items() if v["status"] != "mounted"]
                    if not data["sec_user_agent_set"]:
                        warns.append("SEC_USER_AGENT not set")
                    if not data["finbert_installed"]:
                        warns.append("FinBERT not installed")
                empty = data in (None, {}, [], "")
                status = "WARN" if warns or empty else "PASS"
                detail = "; ".join(warns) if warns else ("empty result" if empty else json.dumps(data, default=str)[:110])
                print(f"{status}  {name:42s} {secs:5.1f}s  {detail}")
            except Exception as exc:
                fails += 1
                print(f"FAIL  {name:42s} {str(exc)[:200]}")
    print(f"\n{'ALL OK' if not fails else f'{fails} FAILED'}")
    return 1 if fails else 0


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--quick", action="store_true")
    sys.exit(asyncio.run(run(p.parse_args().quick)))
