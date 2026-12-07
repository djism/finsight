"""
Evidence retrieval for claims that arrive WITHOUT citations (a legacy v1 memo,
a free-form status update someone typed into Slack).

BM25 over the passage set, with numbers kept as tokens so "$402.8 billion"
retrieves the passage containing 402.8. The top-k passages become the claim's
candidate citations and the normal verifier runs on them. Same shape as a
search stack: retrieve candidates cheaply, then spend the expensive model
only on the top few.
"""
import math
import re
from collections import Counter

from backend.verify.models import Claim, Passage

_STOP = set("""a an the of to in on for and or by with from at as is are was were be been its it this that
these those our their than over into per also has have had will would can could may might not""".split())


def _tok(s: str) -> list[str]:
    s = s.lower().replace(",", "")
    return [t for t in re.findall(r"[a-z]+|\d+(?:\.\d+)?", s) if t not in _STOP]


class BM25:
    def __init__(self, passages: list[Passage], k1: float = 1.4, b: float = 0.75):
        self.passages = passages
        self.docs = [_tok(f"{p.title} {p.text}") for p in passages]
        self.avg = sum(map(len, self.docs)) / max(len(self.docs), 1)
        self.k1, self.b = k1, b
        df = Counter(t for d in self.docs for t in set(d))
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}
        self.tf = [Counter(d) for d in self.docs]

    def search(self, query: str, k: int = 3) -> list[tuple[Passage, float]]:
        q = _tok(query)
        scores = []
        for i, tf in enumerate(self.tf):
            dl = len(self.docs[i])
            s = 0.0
            for t in q:
                if t in tf:
                    f = tf[t]
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / self.avg))
            scores.append((self.passages[i], s))
        scores.sort(key=lambda x: -x[1])
        return [x for x in scores[:k] if x[1] > 0]


def attach_citations(claims: list[Claim], passages: list[Passage], k: int = 3) -> list[Claim]:
    index = BM25(passages)
    out = []
    for c in claims:
        if c.cites:
            out.append(c)
            continue
        hits = index.search(c.text, k)
        out.append(c.model_copy(update={"cites": [p.id for p, _ in hits]}))
    return out
