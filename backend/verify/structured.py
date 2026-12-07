"""
Structured-state checks: when a source has a machine-readable state, check it
in code instead of asking a model.

Financial example: an XBRL fact's period. Engineering example ("What shipped?"):
a claim says "shipped / merged / launched / rolled out to 100%", but the cited
PR is still open or the ticket is still In Progress. A model can miss that
in a long description; a string compare can't.

Passages expose state as a line like `State: MERGED` or `Status: In Progress`,
and rollout as `Rollout: 25%`.
"""
import re

from backend.verify.models import Passage, StageResult, Verdict

DONE_VERBS = re.compile(r"\b(shipped|merged|launched|released|rolled out|completed|complete|delivered|finished|went live|is live|done)\b", re.I)
FULL_ROLLOUT = re.compile(r"\b(100\s?%|all (users|traffic)|fully rolled out|general availability|GA)\b", re.I)
STATE_RE = re.compile(r"^(state|status)\s*:\s*(.+)$", re.I | re.M)
ROLLOUT_RE = re.compile(r"^rollout\s*:\s*(\d+)\s*%", re.I | re.M)
DONE_STATES = {"merged", "closed", "done", "released", "shipped", "resolved", "complete", "completed", "live"}


NEGATED = re.compile(r"\b(not|isn't|hasn't|haven't|wasn't|yet to|no longer|pending)\b(\W+\w+){0,3}?\W+$", re.I)
PARTIAL = re.compile(r"\b(\d{1,2}(\.\d+)?)\s?%")


def _asserts_done(claim_text: str) -> bool:
    for m in DONE_VERBS.finditer(claim_text):
        before = claim_text[:m.start()]
        if NEGATED.search(before):          # "is not yet complete"
            continue
        if m.group(1).lower() == "rolled out" and PARTIAL.search(claim_text[m.end():m.end() + 25]):
            continue                         # "rolled out to 25%" is a partial-rollout claim; numeric stage checks the 25
        return True
    return False


def check_state(claim_text: str, cited: list[Passage]) -> StageResult:
    stated = [(p, m.group(2).strip()) for p in cited for m in STATE_RE.finditer(p.text)]
    if not stated or not _asserts_done(claim_text):
        return StageResult(stage="structured", outcome="skip", detail="no completion claim against a stateful source")

    if FULL_ROLLOUT.search(claim_text):
        for p in cited:
            m = ROLLOUT_RE.search(p.text)
            if m and int(m.group(1)) < 100:
                return StageResult(
                    stage="structured", outcome="fail", verdict=Verdict.CONTRADICTED,
                    detail=f"claim implies full rollout, but {p.id} shows rollout at {m.group(1)}%",
                    evidence_quote=m.group(0), evidence_passage=p.id,
                )
    for p, state in stated:
        if state.lower().split()[0] not in DONE_STATES:
            return StageResult(
                stage="structured", outcome="fail", verdict=Verdict.CONTRADICTED,
                detail=f"claim says it was done, but {p.id} is '{state}'",
                evidence_quote=f"{'State' if 'state' in p.text.lower() else 'Status'}: {state}",
                evidence_passage=p.id,
            )

    return StageResult(stage="structured", outcome="pass",
                       detail="; ".join(f"{p.id} is {s}" for p, s in stated))
