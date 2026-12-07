"""
Repair loop: for a flagged claim, ask the model to rewrite it using only the
evidence, then run the rewrite back through the SAME verifier. A suggestion
is only shown if it verifies; otherwise the claim is just removed.

Generate -> verify -> repair -> re-verify. The model never gets the last word.
"""
import json

from backend.llm import LLMClient
from backend.verify.judge import render_evidence
from backend.verify.models import Claim, ClaimVerdict, Passage, Verdict
from backend.verify.verifier import verify_claim

REPAIR_SYSTEM = """You fix claims that failed fact-checking. Rewrite the claim so that every fact in it is
stated in the evidence. Keep the author's intent where the evidence allows; drop what it doesn't.
Copy numbers exactly. Cite the passage IDs you used. If nothing in the claim can be salvaged,
return {"text": "", "cites": []}. Return only JSON: {"text": "...", "cites": ["id"]}"""

REPAIR_USER = """CLAIM: {claim}
WHY IT FAILED: {reason}

EVIDENCE:
{evidence}"""


def repair_claim(cv: ClaimVerdict, passages: list[Passage], judge, client: LLMClient | None = None,
                 extra_ids: list[str] | None = None) -> dict:
    client = client or LLMClient()
    by_id = {p.id: p for p in passages}
    ids = list(dict.fromkeys([*(cv.claim.cites or []), *(extra_ids or [])]))
    ev = [by_id[i] for i in ids if i in by_id] or passages
    raw = client.chat([{"role": "system", "content": REPAIR_SYSTEM},
                       {"role": "user", "content": REPAIR_USER.format(claim=cv.claim.text, reason=cv.reason,
                                                                       evidence=render_evidence(ev))}],
                      max_tokens=800, json_mode=True)
    try:
        data = json.loads(raw)
        text, cites = str(data.get("text") or "").strip(), list(data.get("cites") or [])
    except (json.JSONDecodeError, AttributeError):
        return {"status": "repair_failed", "text": None}
    if not text:
        return {"status": "remove", "text": None}
    rv = verify_claim(Claim(id=cv.claim.id + "-fix", text=text, cites=cites), passages, judge)
    return {"status": "verified" if rv.verdict == Verdict.SUPPORTED else "rejected",
            "text": text, "cites": cites, "verdict": rv.model_dump(mode="json")}
