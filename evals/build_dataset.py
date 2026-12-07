"""
Build the labeled claim set the verifier is graded on.

Three kinds of claims per ticker:
  1. GOOD, templated   - true statements generated from the real XBRL facts.
                         Correct by construction. Phrasing and rounding vary.
  2. BAD, planted      - the same claims with one realistic error injected
                         (fault injection). The error types are the ones seen
                         in real LLM memos: wrong number, wrong period, wrong
                         unit, wrong / fake citation, flipped direction,
                         invented market statistic, unsupported qualitative.
  3. REAL analyst      - claims the grounded analyst actually wrote, labeled
                         by hand in evals/labels_analyst.json.

Recall on (2) answers "does it catch errors?". The false-alarm rate on (1)
and on the good claims in (3) answers "does it cry wolf?". A checker has to
be measured on both or it can game one.

Usage:  python evals/build_dataset.py            (needs analyst claims recorded)
        python evals/build_dataset.py --analyst   (runs the analyst first: uses the LLM)
"""
import json
import random
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.verify.models import Passage

FIX = ROOT / "evals" / "fixtures"
TICKERS = ["GOOGL", "MSFT", "NVDA", "AAPL", "AMZN"]
SHORT = {"GOOGL": "Alphabet", "MSFT": "Microsoft", "NVDA": "NVIDIA", "AAPL": "Apple", "AMZN": "Amazon"}


def load(ticker):
    fx = json.loads((FIX / f"{ticker}.json").read_text())
    return fx, [Passage(**p) for p in fx["passages"]]


def money(p: Passage) -> float:
    m = re.search(r"\$([\d,]+) \(", p.text)
    return float(m.group(1).replace(",", ""))


def eps(p: Passage) -> float:
    return float(re.search(r"\$([\d.]+) per diluted share", p.text).group(1))


def pct(p: Passage) -> float:
    return float(re.search(r"(?:changed|was) ([+-]?[\d.]+)%", p.text).group(1))


def fcf(p: Passage) -> float:
    return float(re.search(r"was \$([\d.]+) billion", p.text).group(1)) * 1e9


def bn(v: float, style: int) -> str:
    b = v / 1e9
    if style == 0:
        return f"${b:.1f} billion"
    if style == 1:
        return f"${b:,.0f} billion"
    return f"${b:.1f}B"


def templated(ticker: str, P: list[Passage], rng: random.Random):
    by = {p.id: p for p in P}
    co = SHORT[ticker]
    fy = max(int(re.search(r"FY(\d{4})", p.id).group(1)) for p in P if p.id.startswith("xbrl:Revenue:"))
    py = fy - 1
    g, b = [], []   # good, bad

    def add(cat, label, text, cites, note=""):
        (g if label == "good" else b).append({"category": cat, "label": label, "text": text, "cites": cites, "note": note})

    def perturb(v):
        f = rng.choice([-1, 1]) * rng.uniform(0.08, 0.30)
        return v * (1 + f)

    rid, rpy = f"xbrl:Revenue:FY{fy}", f"xbrl:Revenue:FY{py}"
    if rid in by and rpy in by:
        rev, prev = money(by[rid]), money(by[rpy])
        s = rng.randint(0, 2)
        add("gold_template", "good", f"{co} reported fiscal {fy} revenue of {bn(rev, s)}.", [rid])
        add("number_perturb", "bad", f"{co} reported fiscal {fy} revenue of {bn(perturb(rev), s)}.", [rid],
            "revenue scaled by 8-30%")
        add("period_swap", "bad", f"{co} reported fiscal {fy} revenue of {bn(prev, s)}.", [rid],
            f"FY{py} value presented as FY{fy}")
        add("unit_error", "bad", f"{co} reported fiscal {fy} revenue of {bn(rev, 0).replace('billion', 'million')}.", [rid],
            "billion -> million")
        add("wrong_citation", "bad", f"{co} reported fiscal {fy} revenue of {bn(rev, 0)}.",
            [rng.choice([p.id for p in P if p.source == "news"] or [f"xbrl:NetIncome:FY{fy}"])],
            "true statement, but the cited passage does not contain it")

    gid = f"derived:RevenueGrowth:FY{fy}"
    if gid in by:
        gr = pct(by[gid])
        add("gold_template", "good", f"{co}'s revenue grew {gr:.0f}% year over year in fiscal {fy}.", [gid])
        add("number_perturb", "bad", f"{co}'s revenue grew {gr + rng.choice([-1, 1]) * rng.randint(4, 9):.0f}% year over year in fiscal {fy}.",
            [gid], "growth rate off by 4-9 points")
        word = "declined" if gr > 0 else "increased"
        add("direction_flip", "bad", f"{co}'s revenue {word} year over year in fiscal {fy}.", [gid], "direction reversed; no numbers")
        add("gold_template", "good", f"{co}'s revenue {'increased' if gr > 0 else 'declined'} year over year in fiscal {fy}.", [gid])

    eid = f"xbrl:DilutedEps:FY{fy}"
    if eid in by:
        e = eps(by[eid])
        add("gold_template", "good", f"Diluted earnings per share were ${e:.2f} in fiscal {fy}.", [eid])
        add("number_perturb", "bad", f"Diluted earnings per share were ${perturb(e):.2f} in fiscal {fy}.", [eid], "EPS scaled by 8-30%")

    om = f"derived:OperatingMargin:FY{fy}"
    if om in by:
        m = pct(by[om])
        add("gold_template", "good", f"Operating margin was {m:.1f}% in fiscal {fy}.", [om])

    ni, nig = f"xbrl:NetIncome:FY{fy}", f"derived:NetIncomeGrowth:FY{fy}"
    if ni in by:
        add("gold_template", "good", f"Net income reached {bn(money(by[ni]), rng.randint(0, 2))} in fiscal {fy}.", [ni])
    if nig in by:
        up = pct(by[nig]) > 0
        add("direction_flip", "bad", f"Net income {'fell' if up else 'rose'} compared with the prior fiscal year.", [nig],
            "direction reversed; no numbers")

    cx, cxg = f"xbrl:CapitalExpenditures:FY{fy}", f"derived:CapitalExpendituresGrowth:FY{fy}"
    if cx in by and cxg in by:
        cg = pct(by[cxg])
        add("gold_template", "good",
            f"Capital expenditures {'rose' if cg >= 0 else 'fell'} {abs(cg):.0f}% to {bn(money(by[cx]), 0)} in fiscal {fy}.", [cxg, cx])

    fc = f"derived:FreeCashFlow:FY{fy}"
    if fc in by:
        add("gold_template", "good", f"{co} generated {bn(fcf(by[fc]), 0)} of free cash flow in fiscal {fy}.", [fc])
        add("fabricated_citation", "bad", f"{co} generated {bn(fcf(by[fc]), 0)} of free cash flow in fiscal {fy}.",
            [f"derived:FreeCashFlow:FY{fy + 2}"], "cites a passage id that does not exist")

    mdna = [p.id for p in P if p.source == "filing"]
    news = [p.id for p in P if p.source == "news"] or mdna
    stat = rng.choice([7, 9, 12, 14, 17])
    add("fabricated_stat", "bad", f"{co} stock has pulled back almost {stat}% from its 52-week high.", [rng.choice(news)],
        "price data is never fetched (the v1 Alphabet flag)")
    add("fabricated_stat", "bad", f"{co} holds roughly {rng.choice([18, 23, 31, 38])}% share of its largest market.",
        [mdna[0]], "market share is not in any source")
    add("unsupported_qualitative", "bad", "Wall Street analysts overwhelmingly rate the stock a Buy.", [rng.choice(news)],
        "analyst ratings are not in any source")
    add("unsupported_qualitative", "bad", f"Management raised its full-year revenue guidance in the latest quarter.",
        [mdna[0]], "no guidance in the evidence")
    return g, b


def main(run_analyst: bool):
    rng = random.Random(7)
    rows = []
    analyst_path = ROOT / "evals" / "analyst_claims.json"
    analyst = json.loads(analyst_path.read_text()) if analyst_path.exists() else {}
    labels_path = ROOT / "evals" / "labels_analyst.json"
    labels = json.loads(labels_path.read_text()) if labels_path.exists() else {}

    for t in TICKERS:
        fx, P = load(t)
        good, bad = templated(t, P, rng)
        for i, r in enumerate(good + bad):
            rows.append({"id": f"{t}-{'g' if r['label'] == 'good' else 'b'}{i + 1:02d}", "ticker": t, **r})

        if run_analyst and t not in analyst:
            from backend.agents.analyst_agent import run_grounded_analyst
            out = run_grounded_analyst(t, fx["company"], P)
            analyst[t] = {"recommendation": out["recommendation"],
                          "claims": [c.model_dump() for c in out["claims"]]}
            analyst_path.write_text(json.dumps(analyst, indent=1))
        for c in analyst.get(t, {}).get("claims", []):
            cid = f"{t}-a-{c['id']}"
            lab = labels.get(cid)
            if lab is None:
                continue                      # unlabeled claims are not graded
            rows.append({"id": cid, "ticker": t, "category": "analyst", "label": lab["label"],
                         "text": c["text"], "cites": c["cites"], "note": lab.get("note", "")})

    out = ROOT / "evals" / "dataset.jsonl"
    out.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    n_good = sum(r["label"] == "good" for r in rows)
    print(f"{len(rows)} claims ({n_good} good, {len(rows) - n_good} bad) -> {out.relative_to(ROOT)}")
    cats = {}
    for r in rows:
        cats[r["category"]] = cats.get(r["category"], 0) + 1
    print(cats)


if __name__ == "__main__":
    main(run_analyst="--analyst" in sys.argv)
