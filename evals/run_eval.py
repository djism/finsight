"""
Grade every checker on the same labeled claim set.

Systems
  v1_as_shipped      the original critic: original prompt, original truncation
                     (memo fields cut to 500/300/300 chars, evidence to 2,000+1,000),
                     original evidence (XBRL header junk), original fail-open parse.
  v1_full_evidence   original critic prompt, but given every v2 passage and the
                     untruncated memo. Separates "bad evidence" from "bad method".
  v2_deterministic   citation + numeric + structured checks only. No LLM.
  v2_judge_only      citation check + LLM judge. No numeric stage.
  v2_full            citation -> numeric -> structured -> LLM judge (quote-verified).
  v2_full_lexical    v2_full with the offline lexical judge (what CI runs on every push).

Metrics (bad = claim that should be flagged)
  catch rate    flagged bad / all bad          ("does it catch errors?")
  false alarms  flagged good / all good        ("does it cry wolf?")
  precision     flagged bad / all flagged
  coverage      claims the checker actually examined / all claims

Usage
  python evals/run_eval.py                     all systems (LLM calls are cached)
  python evals/run_eval.py --skip v1_full_evidence
  FINSIGHT_REPLAY_ONLY=1 python evals/run_eval.py   replay recorded LLM calls only
"""
import json
import math
import random
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.llm import CacheMiss, LLMClient
from backend.verify.judge import LexicalJudge, LLMJudge, render_evidence
from backend.verify.models import FLAGGED, Claim, Passage, Verdict
from backend.verify.verifier import verify_claim

FIX = ROOT / "evals" / "fixtures"
RESULTS = ROOT / "evals" / "results"
MEMO_SIZE = 7


def load_dataset():
    rows = [json.loads(l) for l in (ROOT / "evals" / "dataset.jsonl").read_text().splitlines() if l.strip()]
    fixtures = {}
    for r in rows:
        if r["ticker"] not in fixtures:
            fx = json.loads((FIX / f"{r['ticker']}.json").read_text())
            fixtures[r["ticker"]] = (fx, [Passage(**p) for p in fx["passages"]])
    return rows, fixtures


# ── v1 critic, reproduced faithfully ──────────────────────────────────────────

def _v1_prompts():
    # Import the real v1 prompt + JSON cleaner so the baseline can't drift from what shipped.
    from backend.agents.critic_agent import CRITIC_PROMPT, CRITIC_SYSTEM_PROMPT, _clean_json
    return CRITIC_PROMPT, CRITIC_SYSTEM_PROMPT, _clean_json


def v1_memos(rows):
    """Pack claims into memos the way v1 saw them: summary / bull / bear text."""
    rng = random.Random(11)
    by_t = defaultdict(list)
    for r in rows:
        by_t[r["ticker"]].append(r)
    memos = []
    for t, rs in by_t.items():
        rs = rs[:]
        rng.shuffle(rs)
        for i in range(0, len(rs), MEMO_SIZE):
            chunk = rs[i:i + MEMO_SIZE]
            memos.append({"ticker": t, "summary": chunk[:4], "bull": chunk[4:6], "bear": chunk[6:]})
    return memos


_STOP = set("the a an of in on to and for was were is are with from by its it fiscal year".split())


def _toks(s):
    return {w for w in re.findall(r"[a-z0-9.$%]+", s.lower()) if w not in _STOP}


def run_v1(rows, fixtures, client, full_evidence: bool):
    CRITIC_PROMPT, CRITIC_SYSTEM_PROMPT, _clean_json = _v1_prompts()
    preds, seen, parse_failures, calls = {}, {}, 0, 0
    for memo in v1_memos(rows):
        fx, P = fixtures[memo["ticker"]]
        summary = " ".join(r["text"] for r in memo["summary"])
        bull = " | ".join(r["text"] for r in memo["bull"])
        bear = " | ".join(r["text"] for r in memo["bear"])
        if full_evidence:
            s_cut, b_cut, r_cut = summary, bull, bear
            source = render_evidence(P)
        else:
            s_cut, b_cut, r_cut = summary[:500], bull[:300], bear[:300]
            source = f"{fx['v1']['filings_text'][:2000]}\n{fx['v1']['news_text'][:1000]}"[:3000]
        visible = f"{s_cut} {b_cut} {r_cut}"
        for r in memo["summary"] + memo["bull"] + memo["bear"]:
            seen[r["id"]] = r["text"] in visible

        prompt = CRITIC_PROMPT.format(ticker=memo["ticker"], recommendation="HOLD", summary=s_cut,
                                      bull_case=b_cut, bear_case=r_cut, revenue="N/A", eps="N/A",
                                      gross_margin="N/A", source_data=source)
        raw = client.chat([{"role": "system", "content": CRITIC_SYSTEM_PROMPT},
                           {"role": "user", "content": prompt}], max_tokens=2500)
        calls += 1
        try:
            flags = json.loads(_clean_json(raw)).get("flagged_claims", [])
        except json.JSONDecodeError:
            parse_failures += 1   # v1 behaviour: 0.6 confidence, zero flags -> looks clean
            flags = []

        members = memo["summary"] + memo["bull"] + memo["bear"]
        flagged_ids = set()
        for f in flags:
            ft = _toks(str(f.get("claim", "")))
            if not ft:
                continue
            best = max(members, key=lambda r: len(ft & _toks(r["text"])) / len(ft | _toks(r["text"])))
            if len(ft & _toks(best["text"])) / len(ft | _toks(best["text"])) >= 0.3 or f.get("claim", "")[:40].lower() in best["text"].lower():
                flagged_ids.add(best["id"])
        for r in members:
            preds[r["id"]] = {"flagged": r["id"] in flagged_ids, "verdict": "FLAGGED" if r["id"] in flagged_ids else "PASSED",
                              "seen": seen[r["id"]]}
    return preds, {"llm_calls": calls, "parse_failures": parse_failures}


# ── v2 systems ────────────────────────────────────────────────────────────────

def run_v2(rows, fixtures, judge, stages):
    preds, infra_errors = {}, 0
    for r in rows:
        _, P = fixtures[r["ticker"]]
        cv = verify_claim(Claim(id=r["id"], text=r["text"], cites=r["cites"]), P, judge, stages)
        if cv.verdict == Verdict.CHECK_FAILED and ("judge call failed" in cv.reason or "judge unavailable" in cv.reason):
            infra_errors += 1
        preds[r["id"]] = {"flagged": cv.verdict in FLAGGED, "verdict": cv.verdict.value, "decided_by": cv.decided_by,
                          "reason": cv.reason, "seen": cv.verdict != Verdict.CHECK_FAILED,
                          "quote": cv.evidence_quote, "passage": cv.evidence_passage}
    return preds, {"judge_decisions": sum(1 for p in preds.values() if p.get("decided_by") == "judge"),
                   "infra_errors": infra_errors,
                   "check_failed": sum(p["verdict"] == "CHECK_FAILED" for p in preds.values())}


# ── metrics ───────────────────────────────────────────────────────────────────

def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (round(max(0, c - h), 3), round(min(1, c + h), 3))


def score(rows, preds):
    bad = [r for r in rows if r["label"] == "bad"]
    good = [r for r in rows if r["label"] == "good"]
    tp = sum(preds[r["id"]]["flagged"] for r in bad)
    fp = sum(preds[r["id"]]["flagged"] for r in good)
    seen = sum(preds[r["id"]]["seen"] for r in rows)
    by_cat = defaultdict(lambda: [0, 0])
    for r in rows:
        key = r["category"] if r["category"] != "analyst" else f"analyst_{r['label']}"
        by_cat[key][0] += preds[r["id"]]["flagged"]
        by_cat[key][1] += 1
    return {
        "n": len(rows), "n_bad": len(bad), "n_good": len(good),
        "catch_rate": round(tp / len(bad), 3), "catch_ci": wilson(tp, len(bad)),
        "false_alarm_rate": round(fp / len(good), 3), "false_alarm_ci": wilson(fp, len(good)),
        "precision": round(tp / (tp + fp), 3) if tp + fp else 0.0,
        "coverage": round(seen / len(rows), 3),
        "by_category": {k: {"flagged": v[0], "n": v[1]} for k, v in sorted(by_cat.items())},
    }


SYSTEMS = ["v1_as_shipped", "v1_full_evidence", "v2_deterministic", "v2_judge_only", "v2_full", "v2_full_lexical"]


def main():
    skip = set()
    if "--skip" in sys.argv:
        skip = set(sys.argv[sys.argv.index("--skip") + 1].split(","))
    only = None
    if "--only" in sys.argv:
        only = set(sys.argv[sys.argv.index("--only") + 1].split(","))
    rows, fixtures = load_dataset()
    import os
    client = LLMClient()                                   # v1 critic runs on the configured model
    judge_model = os.getenv("FINSIGHT_JUDGE_MODEL", client.model)
    llm_judge = LLMJudge(LLMClient(model=judge_model))

    out = {"dataset": {"n": len(rows), "good": sum(r["label"] == "good" for r in rows),
                       "bad": sum(r["label"] == "bad" for r in rows)},
           "model": client.model, "judge_model": judge_model, "systems": {}, "claims": rows, "predictions": {}}
    full = ("citation", "numeric", "structured", "judge")
    plan = {
        "v2_deterministic": lambda: run_v2(rows, fixtures, None, ("citation", "numeric", "structured")),
        "v2_full_lexical": lambda: run_v2(rows, fixtures, LexicalJudge(), full),
        "v2_judge_only": lambda: run_v2(rows, fixtures, llm_judge, ("citation", "judge")),
        "v2_full": lambda: run_v2(rows, fixtures, llm_judge, full),
        "v1_as_shipped": lambda: run_v1(rows, fixtures, client, full_evidence=False),
        "v1_full_evidence": lambda: run_v1(rows, fixtures, client, full_evidence=True),
    }
    for name in SYSTEMS:
        if name in skip or (only and name not in only):
            continue
        try:
            preds, meta = plan[name]()
        except CacheMiss as e:
            print(f"{name:18s} skipped: {e}")
            continue
        if meta.get("infra_errors"):
            print(f"{name:18s} WARNING: {meta['infra_errors']} judge calls failed (API), rerun to fill the cache")
        s = score(rows, preds)
        s.update(meta)
        s["model"] = judge_model if name.startswith("v2") and "lexical" not in name and name != "v2_deterministic" else (client.model if name.startswith("v1") else "none")
        out["systems"][name] = s
        out["predictions"][name] = preds
        print(f"{name:18s} catch {s['catch_rate']:.0%} {s['catch_ci']}  false-alarm {s['false_alarm_rate']:.0%} "
              f"{s['false_alarm_ci']}  precision {s['precision']:.0%}  coverage {s['coverage']:.0%}  {meta}")

    RESULTS.mkdir(parents=True, exist_ok=True)
    prev = RESULTS / "latest.json"
    if prev.exists() and (skip or only):
        old = json.loads(prev.read_text())
        for k, v in old.get("systems", {}).items():
            out["systems"].setdefault(k, v)
            out["predictions"].setdefault(k, old["predictions"].get(k, {}))
    prev.write_text(json.dumps(out, indent=1))
    print(f"-> {prev.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
