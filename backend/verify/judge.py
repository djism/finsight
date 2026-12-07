"""
Entailment judges: does the cited evidence support the claim?

Design choices (each fixes something the v1 critic got wrong):
- The judge sees ONLY the passages the claim cites, in full. No truncation,
  no "here is 3,000 chars of everything, good luck".
- It answers a narrow 3-way NLI question (SUPPORTED / CONTRADICTED /
  NOT_ENOUGH_INFO), not "give the memo a confidence score".
- It must quote the span that supports its verdict, and the quote is checked
  verbatim against the passage. A judge that invents its own evidence gets
  caught the same way an analyst that invents numbers does.
- Fail closed: unparseable output, an unknown label or an API error
  becomes CHECK_FAILED, never a silent pass.
"""
import json
import re

from backend.llm import CacheMiss, LLMClient
from backend.verify.models import Passage, StageResult, Verdict

JUDGE_SYSTEM = """You are a strict fact-checker. You decide whether EVIDENCE supports a CLAIM.

Rules:
- Use ONLY the evidence text. Ignore anything you know from memory.
- SUPPORTED: every factual part of the claim (numbers, periods, direction, entities) is stated in or directly entailed by the evidence.
- CONTRADICTED: the evidence states something incompatible with the claim (different number, opposite direction, different period).
- NOT_ENOUGH_INFO: the evidence does not establish the claim (opinions, forecasts, market data, or facts simply not present).
- Numbers in the claim were already checked by code. Faithful rounding is consistent, not a contradiction
  ($402.8 billion supports "$403 billion"; 17.8% supports "18%"). Only call a number CONTRADICTED if it is clearly different.
- Comparisons ("rose", "fell", "increased to", "up from", "accelerated") need evidence for BOTH sides of the comparison
  in the cited passages, either two values or a stated change. A single current-period value does not support "rose to X".
- Every descriptive word that asserts a fact ("expanding", "record", "higher") must be backed by the evidence.
- Opinions and hedged implications ("strong", "may pressure margins", "positions it for growth") are fine
  as long as the facts they rest on are supported.
- "quote" must be copied EXACTLY, character for character, from the evidence (max 200 chars). Use "" if NOT_ENOUGH_INFO.

Return only JSON: {"verdict": "SUPPORTED|CONTRADICTED|NOT_ENOUGH_INFO", "quote": "...", "reason": "one sentence"}"""

JUDGE_USER = """CLAIM: {claim}

EVIDENCE:
{evidence}"""


def _norm(s: str) -> str:
    s = s.lower().replace("’", "'").replace("“", '"').replace("”", '"')
    s = re.sub(r"[\u2010-\u2015\u2212]", "-", s)          # non-breaking / en / em dashes, minus
    s = re.sub(r"[\s ]+", " ", s)
    return s.strip(" .…\"'")


def quote_in_passages(quote: str, passages: list[Passage]) -> Passage | None:
    """
    The quote must be real text from the cited passages. Models often elide
    with "..." and stitch fragments from two cited passages (e.g. the FY2025
    fact and the computed growth rate); every fragment must still be verbatim.
    Iteration 1 required all fragments in ONE passage (12 correct verdicts
    rejected); iteration 2 still missed stitched sentences and unicode dashes
    (11 more). Both were found by reading the eval's false alarms.
    """
    q = _norm(quote)
    if len(q) < 8:
        return None
    for p in passages:
        if q in _norm(p.text):
            return p
    # Fragments: split on ellipses AND sentence breaks (models often stitch two
    # passages together with no separator). Every fragment must be verbatim.
    parts = [x.strip(" :;,.") for x in re.split(r"\.\.\.|…|(?<=[.;)])\s+(?=[a-z$(])", q)]
    parts = [x for x in parts if len(x) >= 6]
    if not parts:
        return None
    texts = [(p, _norm(p.text)) for p in passages]
    owners = []
    for part in parts:
        owner = next((p for p, t in texts if part in t), None)
        if owner is None:
            return None
        owners.append(owner)
    return owners[0]


def parse_judge_output(raw: str) -> dict | None:
    """Returns the parsed dict, or None if it cannot be trusted."""
    if not raw or not raw.strip():
        return None
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    if str(data.get("verdict", "")).upper() not in {"SUPPORTED", "CONTRADICTED", "NOT_ENOUGH_INFO"}:
        return None
    return data


def render_evidence(passages: list[Passage]) -> str:
    return "\n\n".join(f"[{p.id}] {p.title}\n{p.text}" for p in passages)


class LLMJudge:
    name = "llm_judge"

    def __init__(self, client: LLMClient | None = None):
        self.client = client or LLMClient()

    def judge(self, claim_text: str, cited: list[Passage]) -> StageResult:
        messages = [
            {"role": "system", "content": JUDGE_SYSTEM},
            {"role": "user", "content": JUDGE_USER.format(claim=claim_text, evidence=render_evidence(cited))},
        ]
        try:
            raw = self.client.chat(messages, max_tokens=700, json_mode=True)
        except CacheMiss as e:
            return StageResult(stage="judge", outcome="error", verdict=Verdict.CHECK_FAILED,
                               detail=f"judge unavailable: {e}")
        except Exception as e:  # network, 5xx, rate limits exhausted
            return StageResult(stage="judge", outcome="error", verdict=Verdict.CHECK_FAILED,
                               detail=f"judge call failed: {type(e).__name__}: {str(e)[:120]}")
        return interpret_judge_output(raw, cited)


def interpret_judge_output(raw: str, cited: list[Passage]) -> StageResult:
    data = parse_judge_output(raw)
    if data is None:
        return StageResult(stage="judge", outcome="error", verdict=Verdict.CHECK_FAILED,
                           detail=f"judge output unparseable: {raw[:120]!r}")

    label = data["verdict"].upper()
    quote = str(data.get("quote") or "")
    reason = str(data.get("reason") or "")

    if label == "NOT_ENOUGH_INFO":
        return StageResult(stage="judge", outcome="fail", verdict=Verdict.UNSUPPORTED, detail=reason)

    src = quote_in_passages(quote, cited)
    if src is None:
        # The judge claims support/contradiction but can't point at real text.
        return StageResult(stage="judge", outcome="fail", verdict=Verdict.UNSUPPORTED,
                           detail=f"judge said {label} but its quote is not in the evidence: {quote[:100]!r}")
    verdict = Verdict.SUPPORTED if label == "SUPPORTED" else Verdict.CONTRADICTED
    return StageResult(stage="judge", outcome="pass" if verdict == Verdict.SUPPORTED else "fail",
                       verdict=verdict, detail=reason, evidence_quote=quote, evidence_passage=src.id)


_STOP = set("""a an the of to in on for and or by with from at as is are was were be been its it this that
these those our their his her than then over under into per vs versus also has have had will would can
could may might not no yes year years quarter quarters fiscal company company's reported report reports
approximately about around nearly almost roughly""".split())


class LexicalJudge:
    """
    Offline baseline: content-word overlap between claim and cited passages.
    It never calls an API, so CI can run it on every push. It is deliberately
    simple and is reported in the eval as a baseline, not as the real judge.
    """
    name = "lexical_judge"

    def __init__(self, threshold: float = 0.6):
        self.threshold = threshold

    def judge(self, claim_text: str, cited: list[Passage]) -> StageResult:
        words = [w for w in re.findall(r"[a-z][a-z\-']+", claim_text.lower()) if w not in _STOP and len(w) > 2]
        if not words:
            return StageResult(stage="judge", outcome="fail", verdict=Verdict.UNSUPPORTED,
                               detail="no content words to check")
        text = " ".join(p.text.lower() for p in cited)
        hits = sum(1 for w in words if w.rstrip("s") in text)
        ratio = hits / len(words)
        if ratio >= self.threshold:
            return StageResult(stage="judge", outcome="pass", verdict=Verdict.SUPPORTED,
                               detail=f"{hits}/{len(words)} content words found in cited evidence",
                               evidence_passage=cited[0].id if cited else None)
        return StageResult(stage="judge", outcome="fail", verdict=Verdict.UNSUPPORTED,
                           detail=f"only {hits}/{len(words)} content words found in cited evidence")
