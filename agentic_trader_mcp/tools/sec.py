"""SEC EDGAR: company filings, insider trades (Form 4), and the market-wide filing feed.

All free and keyless; the SEC only asks for a User-Agent with your name and email.
"""

from __future__ import annotations

import datetime as dt
import xml.etree.ElementTree as ET
from typing import Any

from .. import http

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{doc}"
CURRENT_FEED = (
    "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type={form}"
    "&company=&dateb=&owner=include&start=0&count={count}&output=atom"
)

# Form 4 transaction codes that matter most for a sentiment read.
TX_CODES = {
    "P": "open-market buy", "S": "open-market sale", "A": "award/grant",
    "M": "option exercise", "F": "tax withholding", "G": "gift",
}


async def cik_for(ticker: str) -> int:
    data = await http.sec_get(TICKERS_URL, ttl=86_400)
    t = ticker.upper().replace(".", "-")
    for row in data.values():
        if row["ticker"].upper() == t:
            return int(row["cik_str"])
    raise ValueError(f"No SEC filer found for ticker {ticker!r}")


def _recent(sub: dict, forms: set[str] | None, since: dt.date, limit: int) -> list[dict]:
    r = sub["filings"]["recent"]
    out = []
    for i, form in enumerate(r["form"]):
        filed = dt.date.fromisoformat(r["filingDate"][i])
        if filed < since:
            break  # EDGAR lists newest first
        if forms and form not in forms:
            continue
        out.append({
            "form": form,
            "filed": r["filingDate"][i],
            "accession": r["accessionNumber"][i],
            "primary_document": r["primaryDocument"][i],
            "description": r["primaryDocDescription"][i],
            "items": r.get("items", [""] * len(r["form"]))[i],  # 8-K item numbers, e.g. "2.02" = results
        })
        if len(out) >= limit:
            break
    return out


def _url(cik: int, f: dict) -> str:
    return ARCHIVE_URL.format(cik=cik, acc=f["accession"].replace("-", ""), doc=f["primary_document"])


async def get_sec_filings(
    ticker: str,
    forms: list[str] | None = None,
    days: int = 90,
    limit: int = 40,
) -> dict[str, Any]:
    """A company's recent SEC filings, newest first, with links.

    Useful forms: 8-K (major event; item 2.02 = earnings, 1.01 = big contract,
    5.02 = executive change), 10-Q (quarterly report), 10-K (annual report),
    4 (insider trade), SC 13D/13G (5%+ ownership stake), S-1/S-3 (share offering).
    """
    cik = await cik_for(ticker)
    sub = await http.sec_get(SUBMISSIONS_URL.format(cik=cik))
    since = dt.date.today() - dt.timedelta(days=max(1, days))
    filings = _recent(sub, set(forms) if forms else None, since, max(1, min(limit, 200)))
    for f in filings:
        f["url"] = _url(cik, f)
    return {"ticker": ticker.upper(), "company": sub.get("name"), "cik": cik, "filings": filings}


def _text(node: ET.Element | None, path: str) -> str | None:
    if node is None:
        return None
    found = node.find(path)
    if found is None:
        return None
    value = found.find("value")
    return (value.text if value is not None else found.text or "").strip() or None


def parse_form4(xml_text: str) -> dict[str, Any]:
    root = ET.fromstring(xml_text)
    owner = root.find("reportingOwner")
    rel = owner.find("reportingOwnerRelationship") if owner is not None else None
    title = None
    if rel is not None:
        roles = [n for n in ("isDirector", "isOfficer", "isTenPercentOwner") if (rel.findtext(n) or "").strip() in {"1", "true"}]
        title = rel.findtext("officerTitle") or ", ".join(r[2:] for r in roles) or None
    txs = []
    for tx in root.iter("nonDerivativeTransaction"):
        code = (tx.findtext("transactionCoding/transactionCode") or "").strip()
        shares = _text(tx, "transactionAmounts/transactionShares")
        price = _text(tx, "transactionAmounts/transactionPricePerShare")
        acq = _text(tx, "transactionAmounts/transactionAcquiredDisposedCode")
        txs.append({
            "date": _text(tx, "transactionDate"),
            "code": code,
            "meaning": TX_CODES.get(code, "other"),
            "shares": float(shares) if shares else None,
            "price": float(price) if price else None,
            "value": round(float(shares) * float(price)) if shares and price else None,
            "acquired_or_disposed": acq,
        })
    return {
        "insider": owner.findtext("reportingOwnerId/rptOwnerName") if owner is not None else None,
        "role": title,
        "transactions": txs,
    }


async def get_insider_trades(ticker: str, days: int = 90, limit: int = 25) -> dict[str, Any]:
    """Insider buys and sells from Form 4 filings, with a buy/sell summary.

    Open-market buys (code P) by officers and directors are the strongest insider
    signal; sales (S) are common and weaker; grants (A) and tax withholding (F) are noise.
    """
    cik = await cik_for(ticker)
    sub = await http.sec_get(SUBMISSIONS_URL.format(cik=cik))
    since = dt.date.today() - dt.timedelta(days=max(1, days))
    filings = _recent(sub, {"4"}, since, max(1, min(limit, 60)))
    trades, buys, sells = [], 0.0, 0.0
    for f in filings:
        # primaryDocument is often the styled view "xslF345X05/x.xml"; the raw XML drops that folder.
        raw = dict(f, primary_document=f["primary_document"].split("/")[-1])
        try:
            parsed = parse_form4(await http.sec_get(_url(cik, raw), as_text=True, ttl=86_400))
        except Exception as exc:
            trades.append({"filed": f["filed"], "url": _url(cik, f), "error": str(exc)})
            continue
        for tx in parsed["transactions"]:
            if tx["code"] == "P" and tx["value"]:
                buys += tx["value"]
            elif tx["code"] == "S" and tx["value"]:
                sells += tx["value"]
        trades.append({"filed": f["filed"], "url": _url(cik, f), **parsed})
    return {
        "ticker": ticker.upper(),
        "days": days,
        "open_market_buy_value": round(buys),
        "open_market_sale_value": round(sells),
        "filings": trades,
    }


async def get_latest_market_filings(form: str = "8-K", count: int = 100) -> dict[str, Any]:
    """Newest filings of one form type across ALL companies (EDGAR's live feed).

    Good for spotting fresh catalysts market-wide, e.g. form="8-K" for new major events
    or form="4" for the latest insider trades.
    """
    count = max(10, min(count, 100))
    xml_text = await http.sec_get(CURRENT_FEED.format(form=form, count=count), as_text=True, ttl=120)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    root = ET.fromstring(xml_text)
    items = []
    for e in root.findall("a:entry", ns):
        link = e.find("a:link", ns)
        items.append({
            "title": (e.findtext("a:title", default="", namespaces=ns) or "").strip(),
            "updated": e.findtext("a:updated", namespaces=ns),
            "summary": (e.findtext("a:summary", default="", namespaces=ns) or "").strip()[:300],
            "url": link.get("href") if link is not None else None,
        })
    return {"form": form, "filings": items}
