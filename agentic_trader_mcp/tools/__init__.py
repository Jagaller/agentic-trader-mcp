"""Tool modules. Importing this package points yfinance's cache into the project."""

import yfinance as _yf

from .. import config as _config

# set_tz_cache_location moves all three yfinance caches (time zone, cookie, ISIN).
_config.YFINANCE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
_yf.set_tz_cache_location(str(_config.YFINANCE_CACHE_DIR))
