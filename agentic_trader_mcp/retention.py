"""Automatic cleanup: per-store age limits, then a hard size ceiling.

Order of sacrifice when over the size cap (most disposable first):
OpenBB cache -> OpenBB logs -> Maverick's download cache -> old screen results ->
oldest price years -> oldest sentiment days (last, because it can't be re-downloaded).
"""

from __future__ import annotations

import datetime as dt
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import config, history

LAST_RUN: dict[str, Any] = {}


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    if path.is_dir():
        return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    return 0


def _files_by_age(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted((f for f in folder.rglob("*") if f.is_file()), key=lambda f: f.stat().st_mtime)


def _delete_older_than(folder: Path, days: float) -> int:
    cutoff = time.time() - days * 86_400
    n = 0
    for f in _files_by_age(folder):
        if f.stat().st_mtime < cutoff:
            try:
                f.unlink()
                n += 1
            except OSError:
                pass
    return n


def _sqlite(path: Path, *statements: tuple[str, tuple]) -> int:
    """Run deletes on a SQLite file if it and its tables exist. Returns rows deleted."""
    if not path.exists():
        return 0
    n = 0
    try:
        conn = sqlite3.connect(path, timeout=10)
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for sql, params in statements:
                table = sql.split("FROM")[1].split()[0]
                if table in tables:
                    n += conn.execute(sql, params).rowcount
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass
    return n


def _vacuum(path: Path) -> None:
    """Hand freed space back to the disk (skipped quietly if the file is busy)."""
    if not path.exists():
        return
    try:
        conn = sqlite3.connect(path, timeout=5)
        conn.execute("VACUUM")
        conn.close()
    except sqlite3.Error:
        pass


def stores() -> dict[str, Path]:
    return {
        "maverick_prices": config.DATA_DIR / "maverick.db",
        "maverick_download_cache": config.DATA_DIR / "maverick_cache.db",
        "sentiment_history": config.SENTIMENT_DB,
        "openbb_cache": config.OPENBB_DATA_DIR / "cache",
        "openbb_logs": config.OPENBB_DATA_DIR / "logs",
    }


def total_bytes() -> int:
    return _size(config.DATA_DIR) + _size(config.OPENBB_DATA_DIR)


def run_cleanup() -> dict[str, Any]:
    s = stores()
    today = dt.date.today()
    done: dict[str, Any] = {}

    # 1. Age limits
    done["openbb_cache_files_removed"] = _delete_older_than(s["openbb_cache"], config.OPENBB_CACHE_DAYS)
    done["openbb_log_files_removed"] = _delete_older_than(s["openbb_logs"], config.LOG_DAYS)
    price_cutoff = (today - dt.timedelta(days=int(config.PRICE_HISTORY_YEARS * 365.25))).isoformat()
    screen_cutoff = (today - dt.timedelta(days=int(config.SCREEN_RESULTS_DAYS))).isoformat()
    done["price_rows_removed"] = _sqlite(s["maverick_prices"],
        ("DELETE FROM md_price_bars WHERE date < ?", (price_cutoff,)),
        ("DELETE FROM scr_results WHERE date_analyzed < ?", (screen_cutoff,)))
    done["expired_download_cache_rows_removed"] = _sqlite(s["maverick_download_cache"],
        ("DELETE FROM cache WHERE expiry < ?", (time.time(),)))
    done["sentiment_rows_removed"] = history.prune(config.SENTIMENT_HISTORY_DAYS)

    # 2. Size ceiling, most disposable first
    cap = int(config.STORAGE_CAP_GB * 1024**3)
    steps: list[str] = []

    def over() -> bool:
        return total_bytes() > cap

    for f in _files_by_age(s["openbb_cache"]) + _files_by_age(s["openbb_logs"]):
        if not over():
            break
        f.unlink(missing_ok=True)
        steps.append("openbb file")
    if over():
        _sqlite(s["maverick_download_cache"], ("DELETE FROM cache WHERE 1 = ?", (1,)))
        _vacuum(s["maverick_download_cache"])
        steps.append("cleared maverick download cache")
    years = int(config.PRICE_HISTORY_YEARS)
    while over() and years > 2:  # never trim prices below 2 years
        years -= 1
        cutoff = (today - dt.timedelta(days=int(years * 365.25))).isoformat()
        _sqlite(s["maverick_prices"],
                ("DELETE FROM md_price_bars WHERE date < ?", (cutoff,)),
                ("DELETE FROM scr_results WHERE date_analyzed < ?", (cutoff,)))
        _vacuum(s["maverick_prices"])
        steps.append(f"prices trimmed to {years} years")
    while over() and history.drop_oldest_day():
        steps.append("oldest sentiment day")
        if len(steps) > 5000:
            break
    if any(done.values()) or steps:
        for name in ("maverick_prices", "sentiment_history"):
            _vacuum(s[name])

    done["over_cap_actions"] = _summarize(steps)
    done["total_mb_after"] = round(total_bytes() / 1024**2, 1)
    done["ran_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    LAST_RUN.clear()
    LAST_RUN.update(done)
    return done


def _summarize(steps: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for st in steps:
        out[st] = out.get(st, 0) + 1
    return out


async def storage_report() -> dict[str, Any]:
    """How much disk this server's data uses, the limits in force, and the last cleanup."""
    s = stores()
    return {
        "total_mb": round(total_bytes() / 1024**2, 1),
        "cap_gb": config.STORAGE_CAP_GB,
        "stores_mb": {k: round(_size(v) / 1024**2, 2) for k, v in s.items()},
        "limits": {
            "daily_prices_years": config.PRICE_HISTORY_YEARS,
            "screen_results_days": config.SCREEN_RESULTS_DAYS,
            "openbb_cache_days": config.OPENBB_CACHE_DAYS,
            "openbb_log_days": config.LOG_DAYS,
            "sentiment_history_days": config.SENTIMENT_HISTORY_DAYS,
        },
        "folders": {"data": str(config.DATA_DIR), "openbb": str(config.OPENBB_DATA_DIR)},
        "last_cleanup": LAST_RUN or "not yet run",
        "finbert_model_mb_not_counted": round(_size(config.FINBERT_DIR) / 1024**2, 1),
    }
