import sys
import os
import ssl
import certifi
from pathlib import Path

ssl._create_default_https_context = ssl.create_default_context
os.environ['SSL_CERT_FILE'] = certifi.where()

sys.path.append(str(Path(__file__).resolve().parents[2]))


SEVERITY = {"CONTRADICTED": "HIGH", "CHECK_FAILED": "HIGH", "UNSUPPORTED": "MEDIUM", "MISCITED": "LOW"}


def run_pipeline(ticker: str) -> dict:
    """
    v2 pipeline — evidence → grounded analyst → claim-level verifier.

        Evidence   SEC XBRL facts + computed ratios + MD&A chunks + news,
                   as passages with stable IDs (identical for writer and checker)
             ↓
        Analyst    writes atomic claims, each citing passage IDs
             ↓
        Verifier   citation → numeric → state → LLM judge (quote-verified),
                   fail-closed, one verdict per claim
             ↓
        Memo       saved to PostgreSQL with the full verification report

    The v1 critic (critic_agent.run_critic) is kept only as the baseline the
    eval compares against (evals/run_eval.py).
    """
    from backend.agents.analyst_agent import run_grounded_analyst
    from backend.agents.fetcher_agent import fetch_evidence
    from backend.llm import LLMClient
    from backend.verify.judge import LLMJudge
    from backend.verify.verifier import verify_claims

    ticker = ticker.upper().strip()
    try:
        company, passages = fetch_evidence(ticker)
        client = LLMClient()
        analyst = run_grounded_analyst(ticker, company, passages, client)
        if not analyst["parse_ok"] or not analyst["claims"]:
            raise RuntimeError("Analyst output could not be parsed; refusing to publish an unverified memo")
        report = verify_claims(analyst["claims"], passages, LLMJudge(client))

        def section(name):
            return " | ".join(v.claim.text for v in report.verdicts if v.claim.section == name)

        flagged = [{"claim": v.claim.text, "reason": f"{v.verdict.value}: {v.reason}",
                    "severity": SEVERITY.get(v.verdict.value, "MEDIUM")}
                   for v in report.verdicts if v.verdict.value != "SUPPORTED"]
        memo = {
            "ticker": ticker, "company_name": company,
            "summary": " ".join(v.claim.text for v in report.verdicts if v.claim.section == "summary"),
            "bull_case": section("bull"), "bear_case": section("bear"),
            "recommendation": analyst["recommendation"], "metrics": {},
            # support_rate replaces v1's self-reported "confidence"
            "confidence_score": report.support_rate,
            "flagged_claims": flagged,
            "sources_used": {"passages": [p.model_dump() for p in passages],
                             "verification": report.model_dump(mode="json")},
        }
        memo_id, created = None, None
        try:
            from backend.db.memo_store import save_memo
            db_memo = save_memo(memo)
            memo_id, created = str(db_memo.id), db_memo.created_at.isoformat()
        except Exception as e:  # DB is optional for the pipeline itself
            print(f"   ⚠️  memo not saved: {e}")

        return {"success": True, "memo_id": memo_id, "created_at": created,
                **{k: memo[k] for k in ("ticker", "company_name", "recommendation", "confidence_score",
                                        "summary", "bull_case", "bear_case", "metrics", "flagged_claims")},
                "sources": {"passage_ids": [p.id for p in passages]},
                "verification": report.model_dump(mode="json")}
    except Exception as e:
        import traceback
        traceback.print_exc()
        return {"success": False, "ticker": ticker, "error": str(e)}


if __name__ == "__main__":
    import json

    print("Testing FinSight Pipeline...\n")

    # Test with Apple
    result = run_pipeline("AAPL")

    if result["success"]:
        print("\nFINAL RESULT:")
        print(f"Ticker           : {result['ticker']}")
        print(f"Company          : {result['company_name']}")
        print(f"Recommendation   : {result['recommendation']}")
        print(f"Confidence Score : {result['confidence_score']:.2f}")
        print(f"Memo ID          : {result['memo_id']}")
        print(f"\nSummary:")
        print(result['summary'][:400])
        print(f"\nMetrics:")
        for k, v in result['metrics'].items():
            if v:
                print(f"  {k}: {v}")
    else:
        print(f"Pipeline failed: {result.get('error')}")

    print("\n✅ Crew pipeline test complete!")