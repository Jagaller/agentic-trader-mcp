"""agentic-trader-mcp: one MCP server that bundles free, read-only market intelligence.

Native tools live in agentic_trader_mcp/tools. Maverick MCP and OpenBB MCP run as child
processes and are re-exported here under the prefixes maverick_ and openbb_, with
account-changing tools hidden and OpenBB trimmed to the tools that matter for trading.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import shutil
from typing import Any

from fastmcp import FastMCP
from fastmcp.server import create_proxy

from . import __version__, config, history, retention
from .tools import calendar, market_mood, news, screen, sec, sentiment, stock_sentiment

INSTRUCTIONS = """\
Free, read-only market intelligence for U.S. stocks. Nothing here places trades.

Market mood first: get_fear_greed, get_volatility_structure, get_sector_rotation.
Find ideas: screen_market (whole U.S. market), run_predefined_screen, get_stocktwits_trending,
get_latest_market_filings (newest 8-Ks across all companies), get_earnings_calendar.
Prove sentiment on a candidate: proof_of_sentiment (runs the full 5-check test with evidence).
Day trades: get_intraday_vwap (is the price holding above today's VWAP?).
Dig deeper: get_analyst_sentiment, get_options_sentiment, get_short_interest, get_stocktwits,
get_attention (Wikipedia views), get_insider_trades, get_sec_filings, get_stock_news,
get_press_releases, get_news_tone (GDELT), search_hacker_news, score_sentiment (FinBERT),
maverick_* (prices, technicals), openbb_* (fundamentals, short interest, dark pools, SEC text).
Macro: get_market_news, get_economic_calendar.
History: get_sentiment_history (past readings saved by this server; compare before a move).
Run health_check or storage_report if anything seems broken.
"""

READ_ONLY = {"readOnlyHint": True, "openWorldHint": True}

NATIVE_TOOLS = [
    market_mood.get_fear_greed,
    market_mood.get_volatility_structure,
    market_mood.get_sector_rotation,
    stock_sentiment.proof_of_sentiment,
    stock_sentiment.get_stocktwits,
    stock_sentiment.get_stocktwits_trending,
    stock_sentiment.get_analyst_sentiment,
    stock_sentiment.get_options_sentiment,
    stock_sentiment.get_short_interest,
    stock_sentiment.get_attention,
    stock_sentiment.get_intraday_vwap,
    screen.screen_market,
    screen.run_predefined_screen,
    calendar.get_earnings_calendar,
    calendar.get_next_earnings,
    calendar.get_economic_calendar,
    sec.get_sec_filings,
    sec.get_insider_trades,
    sec.get_latest_market_filings,
    news.get_stock_news,
    news.get_press_releases,
    news.get_market_news,
    news.get_news_tone,
    news.search_hacker_news,
    sentiment.score_sentiment,
    sentiment.sentiment_snapshot,
]


def _pick(d: dict, *keys: str) -> dict:
    return {k: d.get(k) for k in keys}


# What each sentiment tool saves to the history (small summaries, not raw posts).
RECORDED = {
    "get_fear_greed": ("fear_greed", None, lambda r: {
        "score": r["score"], "rating": r["rating"],
        **{k: v["score"] for k, v in r["components"].items()}}),
    "get_volatility_structure": ("volatility", None, lambda r: _pick(
        r, "vix9d", "vix", "vix3m", "vvix", "vix_to_vix3m")),
    "get_sector_rotation": ("sector_rotation", None, lambda r: {
        x["etf"]: _pick(x, "return_1w", "return_1m", "return_3m", "above_20d_avg")
        for x in r["sectors_ranked_by_1m"] + [r["spy"]]}),
    "get_stocktwits_trending": ("stocktwits_trending", None, lambda r: {
        "top": [_pick(x, "ticker", "trending_score", "watchlist_count") for x in r["symbols"]]}),
    "get_stocktwits": ("stocktwits", "ticker", lambda r: _pick(
        r, "bull_ratio", "bullish_tagged", "bearish_tagged", "posts", "posts_per_hour", "watchlist_count")),
    "get_analyst_sentiment": ("analyst", "ticker", lambda r: {
        **_pick(r, "upgrades", "downgrades"),
        "price_targets": r.get("price_targets"),
        "eps_revisions_current_q": (r.get("eps_revisions") or {}).get("0q")}),
    "get_options_sentiment": ("options", "ticker", lambda r: {
        **_pick(r, "price", "put_call_volume_ratio", "put_call_oi_ratio"),
        "nearest": (r.get("by_expiration") or [None])[0]}),
    "get_short_interest": ("short_interest", "ticker", lambda r: _pick(
        r, "short_pct_of_float", "days_to_cover", "shares_short", "change_pct_vs_prior_month")),
    "get_attention": ("attention", "company_name", lambda r: _pick(
        r, "wikipedia_article", "attention_ratio", "avg_daily_views_last_7d", "avg_daily_views_prior_30d")),
    "sentiment_snapshot": ("news_sentiment", "ticker", lambda r: {
        **_pick(r, "headline_count", "gdelt_average_tone", "gdelt_recent_tone"),
        "finbert": r.get("finbert_headline_sentiment")}),
    "proof_of_sentiment": ("proof", "ticker", lambda r: {
        "verdict": r["verdict"], "score": r["score"], "style": r["style"],
        **{k: v["pass"] for k, v in r["checks"].items()},
        "relative_volume": r["checks"]["2_volume"]["relative_volume"],
        "signals": {k: v["value"] for k, v in r["checks"]["4_sentiment_shift"]["signals"].items()}}),
}


def _with_history(fn):
    spec = RECORDED.get(fn.__name__)
    if not spec:
        return fn
    kind, ticker_arg, summarize = spec
    return history.recorded(kind, summarize, ticker_arg)(fn)


async def _daily_market_snapshot() -> None:
    """Record market-wide mood once a day even if Hermes doesn't ask, so the history has no gaps."""
    for name in ("get_fear_greed", "get_volatility_structure", "get_sector_rotation"):
        fn = _with_history(next(f for f in NATIVE_TOOLS if f.__name__ == name))
        with contextlib.suppress(Exception):
            await fn()


@contextlib.asynccontextmanager
async def _maintenance(server):
    """Cleanup at start and every 24 hours, plus the daily market snapshot."""
    async def loop():
        while True:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(retention.run_cleanup)
            if config.DAILY_SNAPSHOT:
                await _daily_market_snapshot()
            await asyncio.sleep(24 * 3600)

    task = asyncio.create_task(loop())
    try:
        yield {}
    finally:
        task.cancel()


def _subserver_proxy(name: str, spec: dict[str, Any]) -> FastMCP:
    proxy = create_proxy(
        {"mcpServers": {name: {"command": spec["command"], "args": spec["args"], "env": spec["env"]}}},
        name=f"{name}-proxy",
    )
    allowed = config.ALLOWED_TOOLS.get(name)
    if allowed and not (name == "openbb" and config.OPENBB_ALL_TOOLS):
        proxy.enable(names=set(allowed), components={"tool"}, only=True)
    blocked = config.BLOCKED_TOOLS.get(name)
    if blocked:
        proxy.disable(names=set(blocked), components={"tool"})
    return proxy


def build_server(subservers: dict[str, dict] | None = None, maintenance: bool = True) -> FastMCP:
    mcp = FastMCP("agentic-trader-mcp", instructions=INSTRUCTIONS, version=__version__,
                  lifespan=_maintenance if maintenance else None)

    for fn in NATIVE_TOOLS:
        mcp.tool(_with_history(fn), annotations=READ_ONLY)
    mcp.tool(history.get_sentiment_history, annotations=READ_ONLY)
    mcp.tool(retention.storage_report, annotations=READ_ONLY)

    specs = config.SUBSERVERS if subservers is None else subservers
    status: dict[str, str] = {}
    for name, spec in specs.items():
        if not spec.get("enabled", True):
            status[name] = "disabled in settings"
            continue
        if name == "openbb":
            config.write_openbb_config()
        if shutil.which(spec["command"]) is None:
            status[name] = f"not started: '{spec['command']}' is not installed"
            continue
        mcp.mount(_subserver_proxy(name, spec), namespace=name)
        status[name] = "mounted"

    @mcp.tool(annotations=READ_ONLY)
    async def health_check() -> dict[str, Any]:
        """Show which parts of this server are working and which settings are missing."""
        tools = await mcp.list_tools()
        names = [t.name for t in tools]
        bundled = {}
        for n, s in status.items():
            count = sum(1 for t in names if t.startswith(f"{n}_"))
            if s == "mounted" and count == 0:
                s = "started but not responding (it may still be downloading, or failed to install)"
            bundled[n] = {"status": s, "tools": count}
        return {
            "version": __version__,
            "bundled_servers": bundled,
            "native_tools": [f.__name__ for f in NATIVE_TOOLS],
            "sec_user_agent_set": bool(config.SEC_USER_AGENT),
            "finbert_installed": _finbert_installed(),
            "openbb_data_folder": str(config.OPENBB_DATA_DIR),
            "finbert_folder": str(config.FINBERT_DIR),
            "finbert_downloaded": (config.FINBERT_DIR / "config.json").exists(),
            "total_tools": len(names),
        }

    return mcp


def _finbert_installed() -> bool:
    try:
        import transformers  # noqa: F401
        import torch  # noqa: F401
    except ImportError:
        return False
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the agentic-trader-mcp server.")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = build_server()
    if args.transport == "http":
        server.run(transport="http", host=args.host, port=args.port)
    else:
        server.run()


if __name__ == "__main__":
    main()
