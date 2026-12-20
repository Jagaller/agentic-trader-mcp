# agentic-trader-mcp

The Agentic Trader: one local MCP (Model Context Protocol) server of free, read-only market intelligence, plus the agent's instructions in [`SOUL.md`](SOUL.md).

## Versions

| Version | Date | Changes |
|---|---|---|
| v1.1.0 | 2026-12-20 | `SOUL.md` holds only how the agent behaves; all scheduling lives outside it. The agent acts only when asked. |
| v1.0.0 | 2026-12-20 | First release. `SOUL.md` agent instructions (sentiment-proven swing and day trading, no options, Robinhood Agentic Account only). MCP server with 29 native tools (107 including Maverick and OpenBB): whole-market screener, market mood, proof of sentiment, intraday VWAP for day trades, StockTwits, analysts, options positioning, short interest, attention, SEC filings and insider trades, news and FinBERT sentiment, sentiment history, automatic storage limits. All data stays inside the project folder. |

When you change `SOUL.md` or the server, add a row and update the version in `SOUL.md`, `pyproject.toml` and `agentic_trader_mcp/__init__.py`.

One local MCP (Model Context Protocol) server that gives the Agentic Trader free, read-only market intelligence: whole-market screening, market mood, measurable sentiment (StockTwits, analysts, options positioning, short interest, attention, news tone), SEC filings and insider trades. **It cannot place trades**; trading stays in the Robinhood Trading MCP.

Everything is free and keyless. The only setting you must fill in is `SEC_USER_AGENT` (your name and email), which the SEC asks of every automated client.

## What's inside

| Part | Where it comes from | Tool prefix |
|---|---|---|
| Market mood, sentiment evidence, whole-market screener, calendars, SEC EDGAR, news, GDELT tone, FinBERT | Written for this project | *(none)* |
| Prices, technical indicators, screens, backtesting | [Maverick MCP](https://github.com/wshobson/maverick-mcp) (MIT) | `maverick_` |
| Fundamentals, filings, macro data and more | [OpenBB MCP](https://github.com/openbq-org/OpenBB) (AGPL-3.0) | `openbb_` |

The two bundled servers start automatically as child processes. Hermes sees **one** server with every tool. Maverick's separate "portfolio" tools are hidden, and OpenBB's 1,000+ tools are trimmed to the ~45 that matter for trading (see `ALLOWED_TOOLS` and `BLOCKED_TOOLS` in `agentic_trader_mcp/config.py`).

### Native tools

| Tool | What it does |
|---|---|
| `get_fear_greed` | CNN Fear & Greed Index: 0–100 market mood and its 7 parts |
| `get_volatility_structure` | VIX 9-day / 30-day / 3-month; backwardation = stress |
| `get_sector_rotation` | 11 sector ETFs ranked by 1-week, 1-month, 3-month return vs the S&P 500 |
| `proof_of_sentiment` | Runs the 5-check proof test on a stock and returns PROVEN / NOT PROVEN with evidence |
| `get_stocktwits` | Latest StockTwits posts with self-tagged bullish/bearish counts and post rate |
| `get_stocktwits_trending` | The 30 stocks trending on StockTwits |
| `get_analyst_sentiment` | Upgrades/downgrades, price targets, rating trend, EPS estimate revisions |
| `get_options_sentiment` | Put/call volume and open-interest ratios, at-the-money implied volatility |
| `get_short_interest` | Short % of float, days to cover, change vs prior month |
| `get_attention` | Wikipedia page-view spike ratio (last 7 days vs prior 30) |
| `get_intraday_vwap` | Today's VWAP (volume-weighted average price) and whether the stock is holding above it, for day trades |
| `screen_market` | Screens every U.S.-listed stock by price, liquidity, today's move, 52-week move, revenue/EPS growth, market cap, sector |
| `run_predefined_screen` | Yahoo's ready-made lists: day gainers, most active, small-cap gainers, and more |
| `get_earnings_calendar` | Market-wide upcoming earnings |
| `get_next_earnings` | Next earnings date for specific tickers |
| `get_economic_calendar` | Upcoming economic releases (CPI, jobs, Fed) |
| `get_sec_filings` | A company's recent 8-K, 10-Q, 10-K, Form 4, 13D/G, S-1/S-3 filings |
| `get_insider_trades` | Parsed Form 4 insider buys and sells with dollar totals |
| `get_latest_market_filings` | Newest filings of a form type across all companies (e.g. every new 8-K) |
| `get_stock_news` | Headlines for one stock from Yahoo Finance + Google News |
| `get_press_releases` | Company press releases from PR Newswire, GlobeNewswire, Business Wire, ACCESS Newswire |
| `get_market_news` | CNBC, MarketWatch, Google News Business, Seeking Alpha, Nasdaq, Federal Reserve, SEC |
| `get_news_tone` | GDELT worldwide news tone and coverage volume over time |
| `search_hacker_news` | Hacker News posts or comments (tech-crowd sentiment) |
| `score_sentiment` | FinBERT positive/negative/neutral scores for any texts, run locally |
| `sentiment_snapshot` | One call: headlines + press releases + GDELT tone + FinBERT scores for a stock |
| `get_sentiment_history` | Past sentiment readings this server saved (one per stock per kind per day) |
| `storage_report` | Disk used by each store, the limits in force, and the last cleanup |
| `health_check` | Which parts are working and which settings are missing |

## Requirements (Mac)

- [uv](https://docs.astral.sh/uv/): `curl -LsSf https://astral.sh/uv/install.sh | sh`

## Install

```bash
cd agentic-trader-mcp
uv venv && source .venv/bin/activate
uv pip install -e .                 # core
uv pip install -e ".[sentiment]"    # optional: FinBERT (model saved to ~/.lmstudio/models/ProsusAI/finbert)
cp .env.example .env                # then put your name and email in SEC_USER_AGENT
```

The first start takes a few minutes while uv downloads Maverick and OpenBB. Later starts are fast.

## Connect Hermes

As a child process (stdio), the usual way:

```json
{
  "mcpServers": {
    "agentic-trader-mcp": {
      "command": "/ABSOLUTE/PATH/agentic-trader-mcp/.venv/bin/agentic-trader-mcp"
    }
  }
}
```

Or as a local web server: `agentic-trader-mcp --transport http --port 8765`, then point Hermes at `http://127.0.0.1:8765/mcp`. It listens only on this computer.

## Settings (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `SEC_USER_AGENT` | *(empty)* | **Required for SEC tools.** Your name and email |
| `ATM_ENABLE_MAVERICK` / `ATM_ENABLE_OPENBB` | `true` | Turn a bundled server off if it won't install |
| `ATM_MAVERICK_VERSION` | `v1.2.1` | Maverick release tag |
| `ATM_OPENBB_ALL_TOOLS` | `false` | Show all 1,000+ OpenBB tools instead of the trading set |
| `ATM_FINBERT_DIR` | `~/.lmstudio/models/ProsusAI/finbert` | Where FinBERT is kept (downloaded once, then loaded offline) |
| `ATM_PRICE_HISTORY_YEARS` | `10` | Daily price history kept (Maverick) |
| `ATM_SCREEN_RESULTS_DAYS` | `365` | Saved Maverick screen results kept |
| `ATM_OPENBB_CACHE_DAYS` | `14` | OpenBB download cache kept |
| `ATM_LOG_DAYS` | `14` | OpenBB logs kept |
| `ATM_SENTIMENT_HISTORY_DAYS` | `730` | Sentiment history kept (2 years) |
| `ATM_STORAGE_CAP_GB` | `5` | Hard ceiling for `data/` + `OpenBBUserData/` |
| `ATM_DAILY_MARKET_SNAPSHOT` | `true` | Record Fear & Greed, VIX and sectors once a day |
| `ATM_OPENBB_DATA_DIR` | `<project>/OpenBBUserData` | OpenBB's cache and logs |
| `ATM_DATA_DIR` | `<project>/data` | Maverick's databases and the sentiment history |

## Storage and automatic cleanup

Everything the server stores stays inside the project: `data/` (Maverick's price database and download cache, the sentiment history, yfinance's cookie and time-zone databases, and `data/home/`, the stand-in home folder Maverick and OpenBB run with, which holds OpenBB's settings) and `OpenBBUserData/` (OpenBB's cache and logs). Nothing is written to your home folder except FinBERT in `~/.lmstudio/models` and uv's shared package cache in `~/.cache/uv`. Cleanup runs when the server starts and every 24 hours:

1. **Age limits**: daily prices 10 years, screen results 1 year, OpenBB cache and logs 14 days, sentiment history 2 years.
2. **Size ceiling (5 GB)**: if still over, it deletes the most disposable data first: OpenBB cache, then logs, then Maverick's download cache, then the oldest price years (never below 2 years), and the sentiment history last, because it can't be downloaded again.

**Sentiment history:** each sentiment tool saves a small daily summary (for example a stock's StockTwits bull ratio or its proof-of-sentiment result), and the server records Fear & Greed, VIX and sector returns once a day by itself. About 150 MB a year for 200 stocks. Read it with `get_sentiment_history`.

FinBERT (in `~/.lmstudio/models`) is not counted toward the cap.

## Known limits

- **Yahoo Finance** data comes through `yfinance`, an unofficial library. It can break when Yahoo changes its site, and heavy use gets rate-limited.
- **StockTwits and CNN Fear & Greed** use public endpoints without a key. They are unofficial and could change or be rate-limited.
- **Wikipedia attention** measures English-Wikipedia interest, a proxy for retail attention, not a buy/sell opinion.
- **GDELT** asks for one request every 5 seconds, so `get_news_tone` takes about 10 seconds.
- **Feeds** in `get_market_news` can move or vanish; a failing feed is reported in `feed_errors` and the rest still work.

## Check it works before deploying

```bash
python scripts/smoke_test.py          # calls every tool live, prints PASS / WARN / FAIL
python scripts/smoke_test.py --quick  # skip the bundled servers
```

Unit tests (no internet needed):

```bash
uv pip install -e ".[dev]"
pytest
```
