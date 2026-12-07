"""
Evidence layer: turn raw sources into small, addressable passages.

What was wrong in v1:
- `fetch_filing_text` stripped tags with a regex and kept the first 8,000
  chars. For inline-XBRL filings (every 10-K/10-Q today) the first 8,000 chars
  are the hidden <ix:header> block: "http://fasb.org/us-gaap/2026#Revenues ...".
  The analyst never saw a single sentence of narrative from the filing.
- The analyst and the critic saw different truncations of that text.

What this does instead:
- XBRL facts become one passage per (concept, fiscal year), with the period,
  form and filing date in the text, so a claim about FY2024 can't be
  "supported" by the FY2025 number.
- Ratios (growth, margins, FCF) are computed here in code, with lineage to
  the facts they came from. The LLM is told not to do arithmetic.
- The filing's MD&A section is extracted from the real document body
  (ix:header removed) and chunked into ~900-char passages.
- News articles are one passage each.
The analyst and the verifier receive the identical passage list.
"""
import re
from datetime import date
from typing import Optional

import requests
from bs4 import BeautifulSoup

from backend.verify.models import Passage

CONCEPTS = [
    # (label, candidate us-gaap concepts, unit, kind)
    ("Revenue", ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"], "USD", "money"),
    ("Cost of revenue", ["CostOfRevenue", "CostOfGoodsAndServicesSold"], "USD", "money"),
    ("Operating income", ["OperatingIncomeLoss"], "USD", "money"),
    ("Net income", ["NetIncomeLoss"], "USD", "money"),
    ("Diluted EPS", ["EarningsPerShareDiluted"], "USD/shares", "eps"),
    ("Research and development expense", ["ResearchAndDevelopmentExpense"], "USD", "money"),
    ("Operating cash flow", ["NetCashProvidedByUsedInOperatingActivities"], "USD", "money"),
    ("Capital expenditures", ["PaymentsToAcquirePropertyPlantAndEquipment"], "USD", "money"),
    ("Share repurchases", ["PaymentsForRepurchaseOfCommonStock"], "USD", "money"),
]


def _human(v: float) -> str:
    for s, name in ((1e12, "trillion"), (1e9, "billion"), (1e6, "million")):
        if abs(v) >= s:
            return f"${v / s:,.1f} {name}"
    return f"${v:,.0f}"


def _annual_facts(us_gaap: dict, concepts: list[str], unit: str) -> dict[int, dict]:
    """
    Latest-filed value per fiscal year, full-year duration facts from 10-Ks only.
    Companies switch tags over time (MSFT's `Revenues` stops in 2010), so use the
    candidate concept with the most recent data, not the first one present.
    """
    best: dict[int, dict] = {}
    for concept in concepts:
        rows = us_gaap.get(concept, {}).get("units", {}).get(unit, [])
        by_year: dict[int, dict] = {}
        for r in rows:
            if r.get("form") != "10-K" or not r.get("start"):
                continue
            days = (date.fromisoformat(r["end"]) - date.fromisoformat(r["start"])).days
            if not 350 <= days <= 380:          # v1 never checked this: quarterly rows can share an end date
                continue
            fy = int(r["end"][:4])
            prev = by_year.get(fy)
            if prev is None or r.get("filed", "") > prev.get("filed", ""):
                by_year[fy] = {**r, "concept": concept}
        if by_year and (not best or max(by_year) > max(best)):
            best = by_year
    return best


def xbrl_passages(facts_json: dict, ticker: str) -> list[Passage]:
    company = facts_json.get("entityName", ticker)
    us_gaap = facts_json.get("facts", {}).get("us-gaap", {})
    out: list[Passage] = []
    values: dict[tuple[str, int], tuple[float, str]] = {}

    latest_fy = None
    for label, concepts, unit, kind in CONCEPTS:
        by_year = _annual_facts(us_gaap, concepts, unit)
        for fy in sorted(by_year)[-2:]:
            r = by_year[fy]
            pid = f"xbrl:{label.title().replace(' ', '')}:FY{fy}"
            val = r["val"]
            if kind == "eps":
                amount = f"${val:.2f} per diluted share"
            else:
                amount = f"${val:,.0f} ({_human(val)})"
            text = (f"{company} {label} for fiscal year {fy} (period {r['start']} to {r['end']}), "
                    f"us-gaap:{r['concept']}, reported in Form 10-K filed {r.get('filed')}: {amount}.")
            out.append(Passage(id=pid, source="xbrl", title=f"SEC XBRL · {label} · FY{fy}", text=text,
                               url=f"https://data.sec.gov/api/xbrl/companyfacts/CIK{str(facts_json.get('cik', '')).zfill(10)}.json"))
            values[(label, fy)] = (val, pid)
            latest_fy = max(latest_fy or fy, fy)

    if latest_fy is None:
        return out

    def get(label, fy):
        return values.get((label, fy))

    fy, py = latest_fy, latest_fy - 1
    derived = []
    for label in ("Revenue", "Net income", "Operating income", "Capital expenditures", "Diluted EPS"):
        a, b = get(label, fy), get(label, py)
        if a and b and b[0]:
            g = (a[0] - b[0]) / abs(b[0]) * 100
            derived.append((f"derived:{label.title().replace(' ', '')}Growth:FY{fy}",
                            f"{label} growth FY{fy} vs FY{py}",
                            f"{company} {label.lower()} changed {g:+.1f}% year over year in fiscal year {fy} "
                            f"(FY{fy} {_fmt_val(label, a[0])} vs FY{py} {_fmt_val(label, b[0])}).",
                            [a[1], b[1]]))
    for num_label, name, key in (("Operating income", "operating margin", "OperatingMargin"),
                                 ("Net income", "net margin", "NetMargin"),
                                 ("Research and development expense", "R&D as a share of revenue", "RDRatio")):
        a, rev = get(num_label, fy), get("Revenue", fy)
        if a and rev and rev[0]:
            derived.append((f"derived:{key}:FY{fy}",
                            f"{name} FY{fy}",
                            f"{company} {name} in fiscal year {fy} was {a[0] / rev[0] * 100:.1f}% "
                            f"({_human(a[0])} / {_human(rev[0])} revenue).",
                            [a[1], rev[1]]))
    ocf, capex = get("Operating cash flow", fy), get("Capital expenditures", fy)
    if ocf and capex:
        fcf = ocf[0] - capex[0]
        derived.append((f"derived:FreeCashFlow:FY{fy}", f"free cash flow FY{fy}",
                        f"{company} free cash flow in fiscal year {fy} (operating cash flow minus capital "
                        f"expenditures) was {_human(fcf)} ({_human(ocf[0])} - {_human(capex[0])}).",
                        [ocf[1], capex[1]]))

    for pid, title, text, lineage in derived:
        out.append(Passage(id=pid, source="derived", title=f"Computed · {title}", text=text, derived_from=lineage))
    return out


def _fmt_val(label: str, v: float) -> str:
    return f"${v:.2f}" if label == "Diluted EPS" else _human(v)


def clean_filing_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(["ix:header"]):
        tag.decompose()
    for tag in soup(["script", "style"]):
        tag.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ")).strip()


def v1_filing_text(html: str) -> str:
    """Exactly what v1's fetch_filing_text produced (kept for the before/after)."""
    text = re.sub(r"<[^>]+>", " ", html)
    return re.sub(r"\s+", " ", text).strip()[:8000]


def extract_mdna(text: str, max_chars: int = 9000) -> tuple[str, float]:
    """Find the MD&A body (not the table-of-contents line) and return its opening narrative."""
    start = None
    for m in re.finditer(r"DISCUSSION\s+AND\s+ANALYSIS\s+OF\s+FINANCIAL\s+CONDITION\s+AND\s+RESULTS\s+OF\s+OPERATIONS", text, re.I):
        after = text[m.end():m.end() + 40]
        if re.match(r"\W*\d{1,3}\s+(Item|PART)", after, re.I):     # "... Operations 28 Item 3." = TOC
            continue
        if re.match(r"\W*(in|of|and|\u201d|\"|,)", after, re.I):    # a cross-reference, not a heading
            continue
        start = m.start()
        break
    if start is None:
        return "", 1.0
    section = text[start:]
    # Skip forward-looking-statement boilerplate: jump to the first real
    # sub-heading, ignoring quoted cross-references like '— Overview”'.
    window = section[200:40000]
    for pat in (r"Executive Overview", r"Fiscal \d{4} Highlights", r"\bOVERVIEW\b", r"\bOverview\b",
                r"Results of Operations"):
        hits = [h for h in re.finditer(pat, window)
                if window[h.end():h.end() + 1] not in "”\"’" and not window[max(0, h.start() - 2):h.start()].strip() == "—"]
        if hits:
            section = section[200 + hits[0].start():]
            break
    # Filing tables are almost always "(in millions)"; numbers are matched both raw and scaled.
    scale = 1e6 if re.search(r"in millions", text, re.I) else 1.0
    return section[:max_chars], scale


def chunk(text: str, size: int = 900) -> list[str]:
    sentences = re.split(r"(?<=[.;])\s+(?=[A-Z(])", text)
    chunks, cur = [], ""
    for s in sentences:
        if len(cur) + len(s) > size and cur:
            chunks.append(cur.strip())
            cur = ""
        cur += s + " "
    if cur.strip():
        chunks.append(cur.strip())
    return chunks


def filing_passages(clean_text: str, form: str, filed: str, url: str, company: str) -> list[Passage]:
    mdna, scale = extract_mdna(clean_text)
    return [
        Passage(id=f"mdna:{i + 1}", source="filing", title=f"{form} filed {filed} · MD&A · part {i + 1}",
                text=c, url=url, scale_hint=scale)
        for i, c in enumerate(chunk(mdna))
    ]


def news_passages(articles: list[dict]) -> list[Passage]:
    out = []
    for i, a in enumerate(articles, 1):
        src = a.get("source", {})
        src = src.get("name", "") if isinstance(src, dict) else str(src)
        body = " ".join(x for x in [a.get("title") or "", a.get("description") or ""] if x)
        out.append(Passage(id=f"news:{i}", source="news", title=f"{src} · {(a.get('publishedAt') or '')[:10]}",
                           text=body, url=a.get("url")))
    return out


# ── Live fetching (used by the pipeline and by evals/build_fixtures.py) ───────

class SecClient:
    def __init__(self, user_agent: str):
        self.headers = {"User-Agent": user_agent}

    def get(self, url: str, as_json: bool = True):
        r = requests.get(url, headers=self.headers, timeout=30)
        r.raise_for_status()
        return r.json() if as_json else r.text

    def cik(self, ticker: str) -> Optional[str]:
        for c in self.get("https://www.sec.gov/files/company_tickers.json").values():
            if c["ticker"].upper() == ticker.upper():
                return str(c["cik_str"]).zfill(10)
        return None

    def recent_filings(self, cik: str, forms=("10-K", "10-Q"), n: int = 2) -> list[dict]:
        sub = self.get(f"https://data.sec.gov/submissions/CIK{cik}.json")["filings"]["recent"]
        out = []
        for i, form in enumerate(sub["form"]):
            if form in forms:
                acc = sub["accessionNumber"][i]
                out.append({"form": form, "filed": sub["filingDate"][i], "accession": acc,
                            "doc": sub["primaryDocument"][i],
                            "url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{sub['primaryDocument'][i]}"})
                if len(out) >= n:
                    break
        return out
