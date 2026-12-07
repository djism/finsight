"""
Deterministic numeric verification.

LLM judges are weakest exactly where financial memos are most dangerous:
numbers. "$402.8B" vs "$420.8B" reads as "supported" to a model skimming for
topical overlap. So every quantity in a claim is extracted, normalized
($402.8 billion == 402,836 "in millions" == 402836000000) and matched against
the quantities in the cited passages, with a tolerance derived from the
precision the claim itself states ("$400B" is allowed to round, "$402.84B"
is not).

No LLM is involved in this stage, so it is cheap, fast and fully reproducible.
"""
import re
from dataclasses import dataclass

from backend.verify.models import Passage, StageResult, Verdict

_SCALE = {
    "trillion": 1e12, "t": 1e12,
    "billion": 1e9, "bn": 1e9, "b": 1e9,
    "million": 1e6, "m": 1e6, "mn": 1e6,
    "thousand": 1e3, "k": 1e3,
}

NUM_RE = re.compile(
    r"""
    (?<![\w.@])(?<!\d-)                          # not glued to a word (Q3, FY2025, v2.1, @10) or a date
    (?P<cur>\$|USD\s?)?\s?
    (?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)
    (?!-[A-Za-z])                               # not part of an identifier like 10-Q
    (?!\.\d)
    (?:\s?(?P<unit>%|percent\b|pct\b|trillion\b|billion\b|million\b|thousand\b|bn\b|mn\b|[TBMK]\b))?
    """,
    re.X | re.I,
)


@dataclass
class Quantity:
    raw: str
    value: float          # fully scaled value (e.g. 402.8e9) or percentage points
    kind: str             # "pct" | "num"
    tol: float            # absolute tolerance implied by the stated precision
    explicit_scale: bool  # True if the text gave a unit (billion, %, $...)
    start: int
    end: int


def _precision_tol(num_str: str) -> float:
    s = num_str.replace(",", "")
    if "." in s:
        decimals = len(s.split(".")[1])
        return 0.5 * 10 ** (-decimals)
    trailing = len(s) - len(s.rstrip("0"))
    if trailing == len(s):            # "0"
        return 0.5
    return 0.5 * 10 ** trailing


def extract_quantities(text: str) -> list[Quantity]:
    out: list[Quantity] = []
    for m in NUM_RE.finditer(text):
        num_str, cur, unit = m.group("num"), m.group("cur"), (m.group("unit") or "")
        try:
            base = float(num_str.replace(",", ""))
        except ValueError:
            continue
        unit_l = unit.lower()
        is_pct = unit_l in {"%", "percent", "pct"}
        has_unit = bool(cur) or bool(unit)
        is_int = "." not in num_str

        # Skip things that are not claims about quantities.
        if not has_unit and is_int and 1900 <= base <= 2100 and "," not in num_str:
            continue                                  # a year
        if not has_unit and is_int and base < 10:
            continue                                  # "3 segments", "Item 7"
        prev = text[max(0, m.start() - 6):m.start()].lower()
        if re.search(r"(note|item|part|#|no\.)\s*$", prev):
            continue

        scale = 1.0 if is_pct else _SCALE.get(unit_l, 1.0)
        if is_pct:
            # "30%" means 30, not 25-35: trailing zeros are significant for percentages
            tol = max(0.5 * 10 ** (-len(num_str.split(".")[1])) if "." in num_str else 0.5, 0.05)
        elif scale == 1.0 and is_int:
            tol = 0.5            # bare "$300": trailing zeros only imply rounding with a scale word ("$400 billion")
        else:
            tol = _precision_tol(num_str) * scale
        out.append(Quantity(
            raw=m.group(0).strip(), value=base * scale, kind="pct" if is_pct else "num",
            tol=tol, explicit_scale=has_unit, start=m.start(), end=m.end(),
        ))
    return out


def _candidates(q: Quantity, scale_hint: float) -> list[float]:
    """A table number like '127,577' under '(in millions)' can mean either."""
    if q.kind == "num" and scale_hint != 1.0 and not (q.raw.lower().endswith(("billion", "million", "trillion", "b", "m", "t"))):
        return [q.value, q.value * scale_hint]
    return [q.value]


def _matches(cq: Quantity, pq: Quantity, scale_hint: float) -> bool:
    if cq.kind != pq.kind:
        return False
    eps = 1e-9 * max(abs(cq.value), 1.0)
    return any(abs(abs(cq.value) - abs(c)) <= cq.tol + eps for c in _candidates(pq, scale_hint))


def _near_miss(cq: Quantity, pq: Quantity, scale_hint: float) -> float | None:
    """Same kind of number, same ballpark, different value -> likely contradiction."""
    if cq.kind != pq.kind:
        return None
    best = None
    for c in _candidates(pq, scale_hint):
        if c == 0:
            continue
        ratio = abs(cq.value) / abs(c)
        if cq.kind == "pct":
            close = abs(abs(cq.value) - abs(c)) <= max(15.0, 0.6 * abs(c))
        else:
            close = 0.4 <= ratio <= 2.5
        if close and (best is None or abs(ratio - 1) < abs(best[0] - 1)):
            best = (ratio, c)
    return best[1] if best else None


def _derivable(cq: Quantity, cited: list[Passage], pq_cache: dict) -> str | None:
    """
    Program-aided check: is the claimed number a difference, sum or ratio of
    two numbers that ARE in the cited evidence? Lets "R&D rose $11.8B" pass
    when the passages give $61.1B and $49.3B, and shows the formula instead
    of trusting the model's arithmetic.
    """
    vals: list[float] = []
    for p in cited:
        if p.source not in {"xbrl", "derived"}:   # only structured facts: big tables make coincidences likely
            continue
        for pq in pq_cache.get(p.id) or extract_quantities(p.text):
            if pq.kind == "num" and pq.explicit_scale:
                vals.extend(_candidates(pq, p.scale_hint))
    vals = sorted({v for v in vals if v})[:40]
    for a in vals:
        for b in vals:
            if a == b:
                continue
            if cq.kind == "num":
                for op, r in (("−", a - b), ("+", a + b)):
                    if r > 0 and abs(cq.value - r) <= cq.tol + 1e-9 * r and abs(cq.value) > 1e6:
                        return f"{_fmt(a, 'num')} {op} {_fmt(b, 'num')}"
            else:
                for label, r in (("change", (a - b) / b * 100), ("ratio", a / b * 100)):
                    if abs(abs(cq.value) - abs(r)) <= cq.tol + 1e-9:
                        return (f"({_fmt(a, 'num')} − {_fmt(b, 'num')}) / {_fmt(b, 'num')}" if label == "change"
                                else f"{_fmt(a, 'num')} / {_fmt(b, 'num')}")
    return None


_CTX_STOP = set("""the and for with from that this was were are its into over than about near almost also their
which have has had been year years fiscal quarter months ended period total compared company""".split())


def _same_topic(claim_text: str, passage_text: str, start: int, end: int, window: int = 90) -> bool:
    """
    A number elsewhere only counts as evidence (or as a contradiction) if the
    text around it is about the same thing as the claim. Without this, "$300
    support level" "matched" an unrelated $300 million in a filing table.
    """
    ctx = passage_text[max(0, start - window):end + window].lower()
    words = {w for w in re.findall(r"[a-z]{4,}", claim_text.lower()) if w not in _CTX_STOP}
    return any(re.search(rf"\b{re.escape(w.rstrip('s'))}s?\b", ctx) for w in words)


def _snippet(text: str, start: int, end: int, pad: int = 70) -> str:
    a, b = max(0, start - pad), min(len(text), end + pad)
    return ("…" if a else "") + text[a:b].strip() + ("…" if b < len(text) else "")


def _fmt(v: float, kind: str) -> str:
    if kind == "pct":
        return f"{v:g}%"
    for s, name in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if abs(v) >= s:
            return f"{v / s:,.2f}{name}"
    return f"{v:,.4g}"


def check_numbers(claim_text: str, cited: list[Passage], all_passages: list[Passage]) -> StageResult:
    claim_qs = extract_quantities(claim_text)
    if not claim_qs:
        return StageResult(stage="numeric", outcome="skip", detail="No quantities in claim.")

    cited_ids = {p.id for p in cited}
    others = [p for p in all_passages if p.id not in cited_ids]
    pq_cache = {p.id: extract_quantities(p.text) for p in all_passages}

    matched, problems = [], []
    first_quote, first_pid = None, None
    for cq in claim_qs:
        hit = None
        for p in cited:
            for pq in pq_cache.get(p.id) or extract_quantities(p.text):
                if _matches(cq, pq, p.scale_hint):
                    hit = (p, pq)
                    break
            if hit:
                break
        if hit:
            p, pq = hit
            matched.append(f"{cq.raw} ✓ {p.id}")
            if first_quote is None:
                first_quote, first_pid = _snippet(p.text, pq.start, pq.end), p.id
            continue

        calc = _derivable(cq, cited, pq_cache)
        if calc:
            matched.append(f"{cq.raw} = {calc} (computed from cited evidence)")
            continue

        elsewhere = None
        for p in others:
            if any(_matches(cq, pq, p.scale_hint) and _same_topic(claim_text, p.text, pq.start, pq.end)
                   for pq in pq_cache[p.id]):
                elsewhere = p
                break

        near = None
        for p in cited:
            for pq in pq_cache.get(p.id) or extract_quantities(p.text):
                v = _near_miss(cq, pq, p.scale_hint)
                if v is not None and _same_topic(claim_text, p.text, pq.start, pq.end):
                    near = (p, pq, v)
                    break
            if near:
                break

        if near:
            p, pq, v = near
            detail = f"claim says {cq.raw}; closest figure in cited {p.id} is {_fmt(v, cq.kind)}"
            if elsewhere:
                detail += f" ({cq.raw} is the figure in {elsewhere.id}: wrong period or metric?)"
            problems.append(("CONTRADICTED", cq, detail, _snippet(p.text, pq.start, pq.end), p.id))
        elif elsewhere:
            problems.append(("MISCITED", cq, f"{cq.raw} appears in {elsewhere.id}, not in the cited passage(s)",
                             None, elsewhere.id))
        else:
            problems.append(("UNSUPPORTED", cq, f"{cq.raw} does not appear in any evidence passage", None, None))

    if not problems:
        return StageResult(stage="numeric", outcome="pass", detail="; ".join(matched),
                           evidence_quote=first_quote, evidence_passage=first_pid)

    # Worst problem decides: a contradiction beats a miscitation beats absence.
    rank = {"CONTRADICTED": 0, "UNSUPPORTED": 1, "MISCITED": 2}
    problems.sort(key=lambda x: rank[x[0]])
    kind, _, detail, quote, pid = problems[0]
    return StageResult(
        stage="numeric", outcome="fail", verdict=Verdict(kind),
        detail="; ".join(p[2] for p in problems) + (f" | matched: {', '.join(matched)}" if matched else ""),
        evidence_quote=quote, evidence_passage=pid,
    )
