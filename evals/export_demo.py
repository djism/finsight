"""
Run the real pipeline on the recorded fixtures and export everything the
static demo (demo/) shows. Nothing in the demo is hand-written: every verdict,
quote and metric comes from this script's output.

  python evals/export_demo.py      -> demo/public/data/demo.json
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.agents.critic_agent import _clean_json
from backend.llm import LLMClient
from backend.verify.judge import LLMJudge, interpret_judge_output
from backend.verify.models import FLAGGED, Claim, Passage, VerificationReport, Verdict
from backend.verify.repair import repair_claim
from backend.verify.retrieve import attach_citations
from backend.verify.verifier import verify_claim

FIX = ROOT / "evals" / "fixtures"
OUT = ROOT / "demo" / "public" / "data" / "demo.json"


def verify_all(claims, passages, judge, client, repair=True):
    verdicts = [verify_claim(c, passages, judge) for c in claims]
    report = VerificationReport.from_verdicts(verdicts).model_dump(mode="json")
    if repair:
        for v, rv in zip(verdicts, report["verdicts"]):
            if v.verdict in FLAGGED and v.verdict != Verdict.CHECK_FAILED:
                rv["repair"] = repair_claim(v, passages, judge, client)
    return report


def main():
    import os
    client = LLMClient(model=os.getenv("FINSIGHT_JUDGE_MODEL") or LLMClient().model)
    judge = LLMJudge(client)
    data = {}

    # 1. Alphabet: grounded analyst memo, verified claim by claim
    fx = json.loads((FIX / "GOOGL.json").read_text())
    P = [Passage(**p) for p in fx["passages"]]
    analyst = json.loads((ROOT / "evals" / "analyst_claims.json").read_text())["GOOGL"]
    claims = [Claim(**c) for c in analyst["claims"]]
    data["googl"] = {
        "company": fx["company"], "snapshot_at": fx["snapshot_at"], "filing": fx["filing"],
        "recommendation": analyst["recommendation"], "passages": fx["passages"],
        "report": verify_all(claims, P, judge, client),
    }

    # 2. The real v1 memo (from the March 2026 screenshot), re-checked by v2.
    legacy = json.loads((FIX / "v1_googl_memo.json").read_text())
    lclaims = attach_citations([Claim(id=c["id"], text=c["text"], section=c["section"]) for c in legacy["claims"]], P, k=3)
    data["legacy"] = {**legacy, "retrieved": {c.id: c.cites for c in lclaims},
                      "report": verify_all(lclaims, P, judge, client, repair=False)}

    # 3. "What shipped?" — same verifier on a (synthetic) engineering week
    ws = json.loads((FIX / "what_shipped.json").read_text())
    WP = [Passage(**p) for p in ws["passages"]]
    data["shipped"] = {**{k: ws[k] for k in ("note", "team", "week", "passages", "update", "labels")},
                       "report": verify_all([Claim(**u, section="update") for u in ws["update"]], WP, judge, client)}

    # 4. What broke: concrete before/after artifacts
    garbage = '{"confidence_score": 0.85, "flagged_claims": [{"claim": "revenue grew", "reason": "unsupported" '
    try:
        json.loads(_clean_json(garbage + "\n...truncated"))
        v1_result = "parsed"
    except json.JSONDecodeError:
        v1_result = {"confidence_score": 0.6, "flagged_claims": [],
                     "critique_notes": "Critic evaluation could not be parsed — using default confidence."}
    v2_result = interpret_judge_output(garbage, P[:1]).model_dump(mode="json")
    data["bugs"] = {
        "v1_filing_text": fx["v1"]["filings_text"][:1400],
        "v2_mdna": next(p for p in fx["passages"] if p["id"] == "mdna:1")["text"][:900],
        "windows": {"analyst": {"filings": 4000, "news": 2000}, "critic": {"filings": 2000, "news": 1000},
                    "memo_fields": {"summary": 500, "bull": 300, "bear": 300}},
        "fail_open": {"raw": garbage, "v1": v1_result, "v2": v2_result},
    }

    # 5. Eval results
    res = json.loads((ROOT / "evals" / "results" / "latest.json").read_text())
    it1 = json.loads((ROOT / "evals" / "results" / "iteration1_judge_prompt_r1.json").read_text())
    data["iterations"] = [
        {"name": "iteration 1", "change": "first judge prompt; quote fragments had to come from a single passage",
         "v2_full": it1["systems"]["v2_full"]},
        {"name": "iteration 2", "change": "quote fragments may span cited passages; judge told rounding is consistent and comparisons need both sides; judge model gpt-oss-20b (120b hit the free-tier daily cap)",
         "v2_full": json.loads((ROOT / "evals" / "results" / "iteration2_summary.json").read_text())["v2_full"]},
        {"name": "iteration 3", "change": "quote matcher handles stitched sentences and unicode dashes; fixed a dataset template that wrote 'rose -29%'. No new LLM calls: same judge outputs, re-scored",
         "v2_full": res["systems"]["v2_full"]},
    ]
    data["eval"] = {"model": res["model"], "judge_model": res.get("judge_model", res["model"]), "dataset": res["dataset"], "systems": res["systems"],
                    "claims": res["claims"],
                    "predictions": {k: res["predictions"][k] for k in ("v1_as_shipped", "v2_full", "v2_deterministic")
                                    if k in res["predictions"]}}

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data))
    g = data["googl"]["report"]
    print(f"googl: {g['status']} {g['supported']}/{g['total_claims']} supported; "
          f"legacy: {data['legacy']['report']['supported']}/{data['legacy']['report']['total_claims']}; "
          f"shipped: {data['shipped']['report']['supported']}/{data['shipped']['report']['total_claims']} -> {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
