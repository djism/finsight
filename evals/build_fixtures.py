"""
Snapshot real evidence for the eval + demo.

For each ticker this records, from live SEC EDGAR + NewsAPI:
  - v2 passages (XBRL facts, computed ratios, MD&A chunks, news)
  - the exact context v1 fed its analyst/critic (for the before/after)

Snapshots make the eval reproducible: the evidence a claim was labeled
against never changes underneath the label.

Usage:  EDGAR_UA="YourApp you@example.com" python evals/build_fixtures.py GOOGL MSFT ...
"""
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.verify.evidence import (SecClient, clean_filing_text, filing_passages,
                                     news_passages, v1_filing_text, xbrl_passages)
from backend.tools.news_tool import format_articles_for_llm
from backend.tools.edgar_tool import format_facts_for_llm

OUT = ROOT / "evals" / "fixtures"


def v1_facts(facts_json: dict, ticker: str, cik: str) -> dict:
    """Replica of v1 get_company_facts' selection logic (no duration check)."""
    us_gaap = facts_json.get("facts", {}).get("us-gaap", {})
    ex = {"ticker": ticker, "company_name": facts_json.get("entityName", ticker), "cik": cik}

    def latest(units):
        annual = [u for u in units if u.get("form") == "10-K" and u.get("end", "") >= "2020-01-01"]
        return sorted(annual, key=lambda x: x.get("end", ""))[-1] if annual else None

    for k in ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"]:
        if k in us_gaap:
            r = latest(us_gaap[k].get("units", {}).get("USD", []))
            if r:
                ex["revenue"], ex["revenue_period"] = r["val"], r["end"]
                break
    if "NetIncomeLoss" in us_gaap:
        r = latest(us_gaap["NetIncomeLoss"].get("units", {}).get("USD", []))
        if r:
            ex["net_income"] = r["val"]
    for k in ["EarningsPerShareBasic", "EarningsPerShareDiluted"]:
        if k in us_gaap:
            r = latest(us_gaap[k].get("units", {}).get("USD/shares", []))
            if r:
                ex["eps"] = r["val"]
                break
    return ex


def fetch_news(ticker: str) -> list[dict]:
    key = os.getenv("NEWS_API_KEY")
    if not key:
        from config import NEWS_API_KEY as key
    r = requests.get("https://newsapi.org/v2/everything", timeout=15,
                     params={"q": f"{ticker} stock earnings", "language": "en", "pageSize": 5, "apiKey": key})
    r.raise_for_status()
    return r.json().get("articles", [])


def build(ticker: str, sec: SecClient) -> dict:
    cik = sec.cik(ticker)
    facts = sec.get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json")
    company = facts.get("entityName", ticker)
    filings = sec.recent_filings(cik, n=2)
    htmls = []
    for f in filings:
        htmls.append(sec.get(f["url"], as_json=False))
        time.sleep(0.3)
    articles = fetch_news(ticker)

    latest = filings[0]
    passages = xbrl_passages(facts, ticker)
    passages += filing_passages(clean_filing_text(htmls[0]), latest["form"], latest["filed"], latest["url"], company)
    passages += news_passages(articles)

    # v1 context, reconstructed exactly as v1's fetcher assembled it
    parts = ["=== STRUCTURED FINANCIAL DATA (SEC XBRL) ===", format_facts_for_llm(v1_facts(facts, ticker, cik))]
    for f, html in zip(filings, htmls):
        parts.append(f"\n=== {f['form']} ({f['filed']}) ===")
        parts.append(v1_filing_text(html)[:3000])
    v1_filings_text = "\n".join(parts)

    return {
        "ticker": ticker,
        "company": company,
        "cik": cik,
        "snapshot_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "filing": latest,
        "passages": [p.model_dump() for p in passages],
        "v1": {"filings_text": v1_filings_text, "news_text": format_articles_for_llm(articles, ticker)},
    }


if __name__ == "__main__":
    ua = os.getenv("EDGAR_UA")
    if not ua:
        sys.exit("Set EDGAR_UA to 'AppName contact@domain' (SEC requires a contact).")
    sec = SecClient(ua)
    OUT.mkdir(parents=True, exist_ok=True)
    for t in sys.argv[1:] or ["GOOGL"]:
        fx = build(t.upper(), sec)
        (OUT / f"{t.upper()}.json").write_text(json.dumps(fx, indent=1))
        kinds = {}
        for p in fx["passages"]:
            kinds[p["source"]] = kinds.get(p["source"], 0) + 1
        print(f"{t}: {fx['company']} · {kinds} · filing {fx['filing']['form']} {fx['filing']['filed']}")
