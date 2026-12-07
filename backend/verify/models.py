"""
Data contracts for the verification layer.

The unit of verification is an atomic CLAIM, not a memo. Every claim carries
the IDs of the evidence passages it says it came from, and every claim gets
its own verdict plus a trace of each stage that looked at it.
"""
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class Passage(BaseModel):
    """One addressable piece of evidence. IDs are stable across runs."""
    id: str                                   # e.g. "xbrl:Revenues:FY2025", "mdna:3", "news:2"
    source: str                               # xbrl | derived | filing | news | pr | ticket | doc
    title: str
    text: str
    url: Optional[str] = None
    scale_hint: float = 1.0                   # e.g. 1e6 when the table says "(in millions)"
    derived_from: list[str] = Field(default_factory=list)  # lineage for computed facts


class Claim(BaseModel):
    id: str
    text: str
    cites: list[str] = Field(default_factory=list)
    section: str = "summary"                  # summary | bull | bear | metric | update


class Verdict(str, Enum):
    SUPPORTED = "SUPPORTED"
    CONTRADICTED = "CONTRADICTED"             # evidence says something different
    UNSUPPORTED = "UNSUPPORTED"               # evidence doesn't say it
    MISCITED = "MISCITED"                     # true somewhere, but not in the cited passage
    CHECK_FAILED = "CHECK_FAILED"             # the checker itself broke: never "clean"


FLAGGED = {Verdict.CONTRADICTED, Verdict.UNSUPPORTED, Verdict.MISCITED, Verdict.CHECK_FAILED}


class StageResult(BaseModel):
    stage: str                                # citation | numeric | structured | judge
    outcome: str                              # pass | fail | skip | error
    verdict: Optional[Verdict] = None         # set when this stage decides the claim
    detail: str = ""
    evidence_quote: Optional[str] = None
    evidence_passage: Optional[str] = None


class ClaimVerdict(BaseModel):
    claim: Claim
    verdict: Verdict
    reason: str
    decided_by: str                           # which stage produced the final verdict
    evidence_quote: Optional[str] = None
    evidence_passage: Optional[str] = None
    stages: list[StageResult] = Field(default_factory=list)


class ReportStatus(str, Enum):
    VERIFIED = "VERIFIED"                     # every claim supported
    NEEDS_REVIEW = "NEEDS_REVIEW"             # at least one claim flagged
    CHECK_INCOMPLETE = "CHECK_INCOMPLETE"     # at least one check failed: do not trust


class VerificationReport(BaseModel):
    status: ReportStatus
    total_claims: int
    checked_claims: int                       # claims that got a real verdict
    supported: int
    flagged: int
    check_failed: int
    coverage: float                           # checked / total; v1 had no notion of this
    support_rate: float                       # supported / total; replaces self-reported "confidence"
    verdicts: list[ClaimVerdict]

    @classmethod
    def from_verdicts(cls, verdicts: list[ClaimVerdict]) -> "VerificationReport":
        total = len(verdicts)
        failed = sum(v.verdict == Verdict.CHECK_FAILED for v in verdicts)
        supported = sum(v.verdict == Verdict.SUPPORTED for v in verdicts)
        flagged = sum(v.verdict in FLAGGED and v.verdict != Verdict.CHECK_FAILED for v in verdicts)
        if failed:
            status = ReportStatus.CHECK_INCOMPLETE
        elif flagged:
            status = ReportStatus.NEEDS_REVIEW
        else:
            status = ReportStatus.VERIFIED
        return cls(
            status=status,
            total_claims=total,
            checked_claims=total - failed,
            supported=supported,
            flagged=flagged,
            check_failed=failed,
            coverage=round((total - failed) / total, 4) if total else 0.0,
            support_rate=round(supported / total, 4) if total else 0.0,
            verdicts=verdicts,
        )
