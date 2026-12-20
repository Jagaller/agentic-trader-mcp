"""Local sentiment scoring with FinBERT, plus a one-call sentiment snapshot for a stock."""

from __future__ import annotations

import asyncio
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import news

from .. import config

MODEL = config.FINBERT_REPO  # open-source model trained on financial text

# Only what's needed to run it in PyTorch (skips the TensorFlow and Flax copies).
_FILES = ["config.json", "vocab.txt", "tokenizer*", "special_tokens_map.json",
          "*.safetensors", "pytorch_model.bin"]


class SentimentUnavailable(RuntimeError):
    pass


def ensure_model(model_dir: Path | None = None) -> Path:
    """Download FinBERT into model_dir the first time; afterwards just return the folder."""
    model_dir = model_dir or config.FINBERT_DIR
    if (model_dir / "config.json").exists():
        return model_dir
    try:
        from huggingface_hub import snapshot_download
    except ImportError as exc:
        raise SentimentUnavailable(_INSTALL_HINT) from exc
    model_dir.mkdir(parents=True, exist_ok=True)
    snapshot_download(repo_id=MODEL, local_dir=str(model_dir), allow_patterns=_FILES)
    return model_dir


_INSTALL_HINT = ("FinBERT isn't installed. Install the optional extra: "
                 "pip install 'agentic-trader-mcp[sentiment]'.")


@lru_cache(maxsize=1)
def _pipeline():
    try:
        from transformers import pipeline
    except ImportError as exc:
        raise SentimentUnavailable(_INSTALL_HINT) from exc
    # A folder path is read straight from disk: no Hugging Face lookup, no network.
    path = str(ensure_model())
    return pipeline("text-classification", model=path, tokenizer=path, top_k=None, truncation=True)


def _score_sync(texts: list[str]) -> list[dict[str, Any]]:
    clf = _pipeline()
    out = []
    for text, scores in zip(texts, clf(texts, batch_size=16)):
        probs = {s["label"].lower(): round(s["score"], 4) for s in scores}
        label = max(probs, key=probs.get)
        # net score: positive probability minus negative probability, from -1 to +1
        out.append({
            "text": text[:200],
            "label": label,
            "net": round(probs.get("positive", 0) - probs.get("negative", 0), 4),
            **probs,
        })
    return out


def summarize(scored: list[dict[str, Any]]) -> dict[str, Any]:
    if not scored:
        return {"count": 0}
    n = len(scored)
    counts = {k: sum(1 for s in scored if s["label"] == k) for k in ("positive", "negative", "neutral")}
    return {
        "count": n,
        "mean_net": round(sum(s["net"] for s in scored) / n, 4),
        "pct_positive": round(counts["positive"] / n * 100, 1),
        "pct_negative": round(counts["negative"] / n * 100, 1),
        "pct_neutral": round(counts["neutral"] / n * 100, 1),
    }


async def score_sentiment(texts: list[str]) -> dict[str, Any]:
    """Score headlines, posts or comments as positive / negative / neutral with FinBERT,
    running locally (no API, no cost). net runs from -1 (negative) to +1 (positive).
    Send up to 200 texts per call; StockTwits posts and news headlines both work.
    """
    texts = [t for t in texts if t and t.strip()][:200]
    scored = await asyncio.to_thread(_score_sync, texts)
    return {"model": MODEL, "summary": summarize(scored), "items": scored}


async def sentiment_snapshot(
    ticker: str,
    company_name: str | None = None,
    days: int = 7,
) -> dict[str, Any]:
    """One-call news sentiment read for a stock: headlines (Yahoo Finance + Google News),
    newswire press releases, GDELT worldwide news tone, and FinBERT scores of the headlines
    when FinBERT is installed. For social sentiment, add get_stocktwits; for the full
    pass/fail test, use proof_of_sentiment.
    """
    name = company_name or ticker
    headlines, releases, tone = await asyncio.gather(
        news.get_stock_news(ticker, company_name, days),
        news.get_press_releases(name, days),
        news.gdelt_tone(f'"{name}"', days),
    )
    titles = [i["title"] for i in headlines["items"]]
    try:
        scored = (await score_sentiment(titles)) if titles else {"summary": {"count": 0}, "items": []}
        finbert = scored["summary"]
    except SentimentUnavailable as exc:
        finbert = {"unavailable": str(exc)}
    return {
        "ticker": ticker.upper(),
        "days": days,
        "headline_count": len(titles),
        "finbert_headline_sentiment": finbert,
        "gdelt_average_tone": tone["average_tone"],
        "gdelt_recent_tone": tone["recent_quarter_tone"],
        "press_releases": releases.get("items", [])[:10],
        "top_headlines": headlines["items"][:15],
        "errors": {
            "news_feeds": headlines.get("feed_errors"),
            "press_releases": releases.get("error"),
            "gdelt": tone.get("errors"),
        },
    }
