"""
The verification pipeline. Cheap deterministic checks first, the LLM judge last.

    claim ──► 1. citation   do the cited passage IDs exist?           (code)
          ──► 2. numeric    every number found in cited evidence?     (code)
          ──► 3. structured completion claims vs PR/ticket state      (code)
          ──► 4. judge      does cited evidence entail the claim?     (LLM, quote-verified)

The first stage that produces a failing verdict decides the claim. Code
outranks the model: if the numbers are wrong, it doesn't matter how
convincing the prose is. Every claim is checked; nothing is truncated.
"""
from typing import Protocol

from backend.verify.models import (Claim, ClaimVerdict, Passage, StageResult,
                                   VerificationReport, Verdict)
from backend.verify.numeric import check_numbers
from backend.verify.structured import check_state


class Judge(Protocol):
    name: str

    def judge(self, claim_text: str, cited: list[Passage]) -> StageResult: ...


DEFAULT_STAGES = ("citation", "numeric", "structured", "judge")


def check_citations(claim: Claim, by_id: dict[str, Passage]) -> tuple[StageResult, list[Passage]]:
    if not claim.cites:
        return StageResult(stage="citation", outcome="fail", verdict=Verdict.UNSUPPORTED,
                           detail="claim cites no evidence"), []
    missing = [c for c in claim.cites if c not in by_id]
    cited = [by_id[c] for c in claim.cites if c in by_id]
    if not cited:
        return StageResult(stage="citation", outcome="fail", verdict=Verdict.UNSUPPORTED,
                           detail=f"cited passage(s) do not exist: {', '.join(missing)}"), []
    detail = f"{len(cited)} cited passage(s) found"
    if missing:
        detail += f"; ignoring unknown id(s): {', '.join(missing)}"
    return StageResult(stage="citation", outcome="pass", detail=detail), cited


def verify_claim(claim: Claim, passages: list[Passage], judge: Judge | None,
                 stages: tuple[str, ...] = DEFAULT_STAGES) -> ClaimVerdict:
    by_id = {p.id: p for p in passages}
    trace: list[StageResult] = []

    def decide(res: StageResult) -> ClaimVerdict:
        return ClaimVerdict(claim=claim, verdict=res.verdict, reason=res.detail, decided_by=res.stage,
                            evidence_quote=res.evidence_quote, evidence_passage=res.evidence_passage,
                            stages=trace)

    if "citation" in stages:
        res, cited = check_citations(claim, by_id)
        trace.append(res)
        if res.outcome == "fail":
            return decide(res)
    else:
        cited = list(passages)

    numeric_res = None
    if "numeric" in stages:
        numeric_res = check_numbers(claim.text, cited, passages)
        trace.append(numeric_res)
        if numeric_res.outcome == "fail":
            return decide(numeric_res)

    if "structured" in stages:
        res = check_state(claim.text, cited)
        trace.append(res)
        if res.outcome == "fail":
            return decide(res)

    if "judge" in stages and judge is not None:
        res = judge.judge(claim.text, cited)
        trace.append(res)
        if res.verdict == Verdict.SUPPORTED and numeric_res and numeric_res.outcome == "pass" and not res.evidence_quote:
            res.evidence_quote, res.evidence_passage = numeric_res.evidence_quote, numeric_res.evidence_passage
        return decide(res)

    # No judge configured: deterministic stages passing is the best we can say.
    last = numeric_res if (numeric_res and numeric_res.outcome == "pass") else None
    if last is None:
        return ClaimVerdict(claim=claim, verdict=Verdict.UNSUPPORTED, decided_by="none",
                            reason="no stage could confirm this claim", stages=trace)
    return ClaimVerdict(claim=claim, verdict=Verdict.SUPPORTED, decided_by="numeric", reason=last.detail,
                        evidence_quote=last.evidence_quote, evidence_passage=last.evidence_passage,
                        stages=trace)


def verify_claims(claims: list[Claim], passages: list[Passage], judge: Judge | None,
                  stages: tuple[str, ...] = DEFAULT_STAGES) -> VerificationReport:
    return VerificationReport.from_verdicts([verify_claim(c, passages, judge, stages) for c in claims])
