"""Unit tests for the v2 verification layer. No network, no API key."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.verify.judge import LexicalJudge, interpret_judge_output
from backend.verify.models import Claim, Passage, ReportStatus, StageResult, Verdict, VerificationReport
from backend.verify.numeric import check_numbers, extract_quantities
from backend.verify.retrieve import BM25
from backend.verify.structured import check_state
from backend.verify.verifier import verify_claim, verify_claims

REV25 = Passage(id="xbrl:Revenue:FY2025", source="xbrl", title="Revenue FY2025",
                text="Alphabet Inc. Revenue for fiscal year 2025: $402,836,000,000 ($402.8 billion).")
REV24 = Passage(id="xbrl:Revenue:FY2024", source="xbrl", title="Revenue FY2024",
                text="Alphabet Inc. Revenue for fiscal year 2024: $350,018,000,000 ($350.0 billion).")
MDNA = Passage(id="mdna:1", source="filing", title="10-Q MD&A", scale_hint=1e6,
               text="Consolidated revenues $ 102,346 $ 127,577 $ 25,231 25 % Operating margin 31 % 32 %")
NEWS = Passage(id="news:1", source="news", title="news", text="Cramer says chartist sees signs of a rally in Alphabet stock.")
P = [REV25, REV24, MDNA, NEWS]


# ── numeric ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "Revenue was $402.8 billion in fiscal 2025.",
    "Revenue was $403 billion in fiscal 2025.",
    "Revenue was about $400 billion in fiscal 2025.",
    "Revenue was $402,836,000,000 in fiscal 2025.",
])
def test_numeric_accepts_faithful_rounding(text):
    assert check_numbers(text, [REV25], P).outcome == "pass"


def test_numeric_contradiction_on_wrong_number():
    r = check_numbers("Revenue was $420.8 billion in fiscal 2025.", [REV25], P)
    assert r.verdict == Verdict.CONTRADICTED


def test_numeric_detects_wrong_period():
    r = check_numbers("Revenue was $350.0 billion in fiscal 2025.", [REV25], P)
    assert r.verdict == Verdict.CONTRADICTED and "xbrl:Revenue:FY2024" in r.detail


def test_numeric_detects_wrong_unit():
    assert check_numbers("Revenue was $402.8 million.", [REV25], P).verdict == Verdict.UNSUPPORTED


def test_numeric_flags_number_found_only_elsewhere_as_miscited():
    assert check_numbers("Revenue was $402.8 billion.", [NEWS], P).verdict == Verdict.MISCITED


def test_numeric_scales_table_values_in_millions():
    assert check_numbers("Q3 revenue rose 25% to $127.6 billion.", [MDNA], P).outcome == "pass"


def test_numeric_unsupported_stat_like_the_v1_alphabet_flag():
    r = check_numbers("The stock has pulled back almost 12% from its high.", [NEWS], P)
    assert r.verdict == Verdict.UNSUPPORTED


def test_numeric_recomputes_derived_numbers():
    r = check_numbers("Revenue rose $52.8 billion to $402.8 billion.", [REV25, REV24], P)
    assert r.outcome == "pass" and "computed" in r.detail


def test_percent_trailing_zero_is_exact():
    p = Passage(id="t", source="ticket", title="t", text="Rollout: 25%")
    assert check_numbers("Rolled out to 30% of traffic.", [p], [p]).outcome == "fail"


def test_extraction_ignores_years_dates_and_identifiers():
    qs = extract_quantities("In Q3 2026 the 10-Q (filed 2026-11-18) Item 7 showed NDCG@10 of 0.41")
    assert [q.raw for q in qs] == ["0.41"]


# ── judge: fail closed, quotes must be real ───────────────────────────────────

@pytest.mark.parametrize("raw", ["", "not json", '{"verdict": "MAYBE"}', '{"confidence_score": 0.85, "flagged'])
def test_judge_garbage_is_check_failed_not_clean(raw):
    assert interpret_judge_output(raw, [REV25]).verdict == Verdict.CHECK_FAILED


def test_judge_supported_requires_verbatim_quote():
    ok = interpret_judge_output('{"verdict":"SUPPORTED","quote":"$402,836,000,000 ($402.8 billion)","reason":"r"}', [REV25])
    fake = interpret_judge_output('{"verdict":"SUPPORTED","quote":"revenue grew 15% to a record","reason":"r"}', [REV25])
    assert ok.verdict == Verdict.SUPPORTED
    assert fake.verdict == Verdict.UNSUPPORTED


def test_quote_may_stitch_cited_passages_but_every_fragment_must_be_real():
    stitched = '{"verdict":"SUPPORTED","quote":"$402,836,000,000 ($402.8 billion). $350,018,000,000 ($350.0 billion).","reason":"r"}'
    padded = '{"verdict":"SUPPORTED","quote":"$402,836,000,000 ($402.8 billion). revenue jumped to a record $999 billion.","reason":"r"}'
    assert interpret_judge_output(stitched, [REV25, REV24]).verdict == Verdict.SUPPORTED
    assert interpret_judge_output(padded, [REV25, REV24]).verdict == Verdict.UNSUPPORTED


def test_judge_not_enough_info_is_unsupported():
    assert interpret_judge_output('{"verdict":"NOT_ENOUGH_INFO","quote":"","reason":"r"}', [REV25]).verdict == Verdict.UNSUPPORTED


# ── verifier ──────────────────────────────────────────────────────────────────

def test_uncited_and_fabricated_citations_fail_first():
    assert verify_claim(Claim(id="a", text="x", cites=[]), P, None).verdict == Verdict.UNSUPPORTED
    v = verify_claim(Claim(id="b", text="Revenue was $402.8 billion.", cites=["xbrl:Revenue:FY2031"]), P, None)
    assert v.verdict == Verdict.UNSUPPORTED and v.decided_by == "citation"


def test_code_overrides_judge_on_numbers():
    class AlwaysYes:
        name = "yes"
        def judge(self, text, cited):
            return StageResult(stage="judge", outcome="pass", verdict=Verdict.SUPPORTED)
    v = verify_claim(Claim(id="c", text="Revenue was $420.8 billion.", cites=[REV25.id]), P, AlwaysYes())
    assert v.verdict == Verdict.CONTRADICTED and v.decided_by == "numeric"


def test_report_with_a_failed_check_is_never_verified():
    class Broken:
        name = "broken"
        def judge(self, text, cited):
            return interpret_judge_output("<<garbage>>", cited)
    r = verify_claims([Claim(id="d", text="Revenue was $402.8 billion.", cites=[REV25.id])], P, Broken())
    assert r.status == ReportStatus.CHECK_INCOMPLETE and r.coverage == 0.0


def test_every_claim_is_checked_regardless_of_length():
    claims = [Claim(id=f"c{i}", text=f"Revenue was $402.8 billion. {'Padding text. ' * 40}", cites=[REV25.id]) for i in range(20)]
    r = verify_claims(claims, P, LexicalJudge())
    assert r.total_claims == 20 and len(r.verdicts) == 20


# ── structured state ──────────────────────────────────────────────────────────

def test_shipped_claim_against_open_pr_is_contradicted():
    pr = Passage(id="pr:1", source="pr", title="PR", text="State: OPEN\nAdds a feature.")
    assert check_state("Shipped the feature.", [pr]).verdict == Verdict.CONTRADICTED


def test_full_rollout_claim_against_partial_rollout():
    t = Passage(id="t:1", source="ticket", title="T", text="Status: In Progress\nRollout: 25%")
    r = check_state("The flag is fully rolled out to 100% of traffic.", [t])
    assert r.verdict == Verdict.CONTRADICTED and "25%" in r.detail


def test_state_check_respects_negation_and_partial_rollout():
    t = Passage(id="t:1", source="ticket", title="T", text="Status: In Progress\nRollout: 25%")
    assert check_state("The A/B test is not yet complete.", [t]).outcome == "skip"
    assert check_state("Rewrites are rolled out to 25% of US traffic.", [t]).outcome == "skip"


def test_coincidental_number_elsewhere_is_not_evidence():
    table = Passage(id="mdna:9", source="filing", title="t", text="Other income included a $300 million gain on equity securities.")
    r = check_numbers("The stock is stabilizing near the key $300 support level.", [NEWS], P + [table])
    assert r.verdict == Verdict.UNSUPPORTED


# ── retrieval ─────────────────────────────────────────────────────────────────

def test_bm25_retrieves_passage_by_number():
    hits = BM25(P).search("revenue of $402.8 billion", k=1)
    assert hits[0][0].id == "xbrl:Revenue:FY2025"


# ── eval regression gate (replays recorded LLM calls; no API key needed) ──────

RESULTS = ROOT / "evals" / "results" / "latest.json"


@pytest.mark.skipif(not RESULTS.exists(), reason="no recorded eval")
def test_eval_regression_gate(monkeypatch):
    monkeypatch.setenv("FINSIGHT_REPLAY_ONLY", "1")
    sys.path.insert(0, str(ROOT / "evals"))
    import run_eval
    from backend.llm import LLMClient
    from backend.verify.judge import LLMJudge

    recorded = json.loads(RESULTS.read_text())["systems"]
    rows, fixtures = run_eval.load_dataset()
    full = ("citation", "numeric", "structured", "judge")

    for name, judge, stages in [
        ("v2_deterministic", None, ("citation", "numeric", "structured")),
        ("v2_full", LLMJudge(LLMClient(model=recorded.get("v2_full", {}).get("model") or LLMClient().model, replay_only=True)), full),
    ]:
        if name not in recorded:
            continue
        preds, meta = run_eval.run_v2(rows, fixtures, judge, stages)
        s = run_eval.score(rows, preds)
        assert meta["infra_errors"] == 0, "judge cache miss: prompts changed, re-record with evals/run_eval.py"
        assert s["catch_rate"] >= recorded[name]["catch_rate"] - 0.02, name
        assert s["false_alarm_rate"] <= recorded[name]["false_alarm_rate"] + 0.02, name
