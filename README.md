# FinSight
### LLM-written research memos, with every claim checked against its source

<p align="center">
  <a href="https://djism.github.io/finsight/"><b>▶ Live demo</b></a> ·
  <a href="#the-eval">Eval</a> ·
  <a href="#what-broke-in-v1-and-how-i-fixed-it">What broke in v1</a> ·
  <a href="#run-it">Run it</a>
</p>

<p align="center">
  <a href="https://github.com/djism/finsight/actions/workflows/ci.yml"><img src="https://github.com/djism/finsight/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
</p>

FinSight writes investment memos from SEC filings. v1 (March 2026) had a "critic" agent that gave each memo a confidence score.
When I went back to it, the critic turned out to be mostly noise: it flagged correct claims about as often as wrong ones, it checked
claims against less evidence than the writer had (and both had almost none), and it reported a clean memo when it crashed.

**v2 is a verification layer.** The analyst writes atomic claims that cite evidence passages. Every claim then goes through
deterministic checks first and an LLM judge last, and the whole checker is graded on a labeled set of 159 claims.

| on 159 labeled claims (70 wrong, 89 correct) | v1 critic | v2 |
|---|---|---|
| wrong claims caught | 76% | **100%** (95% CI 95–100%) |
| false alarms on correct claims | 74% | **8%** (95% CI 4–15%) |
| precision of flags | 45% | **91%** |
| checker crash | reported as 0.6 confidence, 0 flags | `CHECK_FAILED`, memo marked incomplete |

<sub>v1 ran on `gpt-oss-120b`, v2's judge on the smaller `gpt-oss-20b`. Fixes were made after reading errors on this same set, so v2's numbers are optimistic until checked on fresh claims. Details and every remaining mistake are in the <a href="https://djism.github.io/finsight/#eval">demo's Eval tab</a>.</sub>

---

## How a claim gets checked

```
 evidence ─ SEC XBRL facts (one passage per metric × fiscal year, period + filing date in the text)
            ratios computed in code with lineage (growth, margins, FCF)
            MD&A chunks from the latest 10-K/10-Q (real body text, ix:header removed)
            news articles
            → stable passage IDs; the writer and the checker see the identical list

 analyst ─ writes atomic claims: {"text": "...", "cites": ["xbrl:Revenue:FY2025", "mdna:1"]}

 verifier, per claim (the first failing stage decides; code outranks the model)
   1 citation    code  cited IDs exist                                   → UNSUPPORTED
   2 numeric     code  every quantity is in the cited passages,          → CONTRADICTED / UNSUPPORTED / MISCITED
                       normalized ($402.8B = 402,836 "in millions"),
                       tolerance from the claim's own precision,
                       derived numbers recomputed (a − b, a / b)
   3 state       code  "shipped / merged / 100%" vs PR or ticket state   → CONTRADICTED
   4 judge       LLM   SUPPORTED / CONTRADICTED / NOT_ENOUGH_INFO on the
                       cited passages only; its quote must be verbatim   → fail-closed: CHECK_FAILED

 repair ─ flagged claims get a rewrite, which must pass the same verifier before it's suggested
```

Code lives in [`backend/verify/`](backend/verify): [`evidence.py`](backend/verify/evidence.py),
[`numeric.py`](backend/verify/numeric.py), [`structured.py`](backend/verify/structured.py),
[`judge.py`](backend/verify/judge.py), [`verifier.py`](backend/verify/verifier.py),
[`retrieve.py`](backend/verify/retrieve.py) (BM25 for uncited text), [`repair.py`](backend/verify/repair.py).

The same verifier runs on a synthetic "what shipped this week?" engineering update (PRs, tickets, an OKR doc) in the
[demo](https://djism.github.io/finsight/#shipped). "Shipped" against a PR that is still open, or "100% rollout"
against a ticket at 25%, is caught by a string compare, with no model call.

---

## What broke in v1, and how I fixed it

**1. Neither agent ever read the filing, and the checker saw half of what the writer saw.**
`fetch_filing_text` stripped tags with a regex and kept the first 8,000 characters. In an inline-XBRL filing those are the
hidden `<ix:header>` block: `http://fasb.org/us-gaap/2026#Revenues http://fasb.org/us-gaap/2026#Nonoperating…`.
On top of that, the analyst got 4,000 + 2,000 characters of filings and news while the critic got 2,000 + 1,000
([`critic_agent.py:87`](backend/agents/critic_agent.py#L87)). So the memo was written from three XBRL numbers and a few headlines.
**Fix:** a real evidence layer (MD&A body text, one passage per XBRL fact and year, ratios computed in code),
shared verbatim by the writer and the checker, with claims citing passage IDs.

**2. The checker silently skipped work and reported it as clean.**
If the critic's JSON didn't parse it returned `confidence=0.6, flagged_claims=[]`, which is indistinguishable from a clean memo.
It also only read `summary[:500]`, `bull_case[:300]` and `bear_case[:300]`. That one was latent: the memos I measured
happened to fit. **Fix:** the unit is the claim, not the memo; every claim gets a verdict; any checker failure is
`CHECK_FAILED` and the report becomes `CHECK_INCOMPLETE`; coverage is reported next to the score. The self-reported
"confidence" is replaced by supported / total.

**3. Nobody had measured whether the critic was right.** My tests covered schemas and the JSON contract, not judgment.
**Fix:** a labeled eval ([`evals/`](evals)) of 159 claims over Alphabet, Microsoft, NVIDIA, Apple and Amazon:
correct claims generated from real XBRL facts, the same claims with planted errors (wrong number, period, unit, citation,
fake citation ID, flipped direction, invented market statistic, unsupported qualitative), and 60 real analyst claims labeled
by hand. It reports catch rate and false-alarm rate with Wilson intervals, plus ablations.

The eval paid for itself straight away: the first full run had a 21% false-alarm rate, and most of those were **bugs in my
own checker**, not the model. The judge correctly answered SUPPORTED but quoted text stitched from two cited passages, and my
quote matcher rejected it. One more was a bug in my dataset template ("rose -29%"). The iteration log is in the demo.

Also: Groq retired `llama-3.3-70b-versatile`, which had been hard-coded, so every run 404'd. The model is now config, and all LLM
calls go through a record/replay cache ([`backend/llm.py`](backend/llm.py)), so CI re-runs the full eval with no API key
and fails if catch rate or false-alarm rate regress ([`tests/test_verify.py`](tests/test_verify.py)).

---

## The eval

```bash
python evals/build_fixtures.py GOOGL MSFT NVDA AAPL AMZN   # snapshot SEC + news evidence (needs EDGAR_UA)
python evals/build_dataset.py                              # 159 labeled claims -> evals/dataset.jsonl
python evals/run_eval.py                                   # v1 baseline + v2 ablations -> evals/results/latest.json
FINSIGHT_REPLAY_ONLY=1 python evals/run_eval.py            # same, from recorded LLM calls only
python evals/export_demo.py                                # everything the demo shows -> demo/public/data/demo.json
```

| system | catch | false alarms | precision | LLM |
|---|---|---|---|---|
| v1 critic, as shipped | 76% | 74% | 45% | gpt-oss-120b |
| v2, code only (citation + numeric + state) | 91% | 11% | 87% | none |
| v2, full pipeline | **100%** | **8%** | **91%** | gpt-oss-20b |
| v2, offline lexical judge (CI smoke test) | 93% | 32% | 70% | none |

The remaining false alarms are mostly hedged opinions ("may pressure margins") that the small judge treats as factual.
The right fix is structural (opinions in their own field), not more prompt tuning on the same set.

---

## Techniques, and where they come from

Atomic claim decomposition (FActScore; DeepMind's SAFE) · citation-required generation · NLI-style grounding checks ·
extractive evidence (the judge must quote) · program-aided checks for numbers (PAL) · retrieve → verify → revise (RARR) ·
fail-closed abstention · eval-driven development with planted faults · record/replay of model calls.

---

## Stack

Python · FastAPI · Pydantic · SEC EDGAR (XBRL companyfacts + filing documents) · NewsAPI · Groq (`gpt-oss-120b` / `gpt-oss-20b`) ·
PostgreSQL (memos and verification reports) · React + Vite (demo, deployed to GitHub Pages) · Docker · GitHub Actions.

Corrections to the v1 README: the orchestrator is a plain sequential pipeline ([`crew.py`](backend/agents/crew.py)), not
LangGraph; and the pgvector `embedding` column exists in the schema but was never populated, so there is no semantic search.

## Run it

```bash
python -m venv finsight-env && source finsight-env/bin/activate
pip install -r requirements.txt
cp .env.example .env               # GROQ_API_KEY, NEWS_API_KEY; optional LLM_MODEL
pytest tests/                      # unit tests + eval regression gate (replays recorded calls)
python backend/api/main.py         # POST /api/v1/analyze {"ticker": "NVDA"} -> memo + per-claim verification
cd demo && npm install && npm run dev
```

## v1

The original memo view, for reference: [`assets/demo_memo.png`](assets/demo_memo.png). It is re-checked claim by claim in the
demo's "Verify a memo → v1 memo" view: v2 supports 2 of its 11 claims; v1's critic had flagged 2.

---

**Dhananjay Sharma** · [LinkedIn](https://www.linkedin.com/in/dsharma2496/) · [Portfolio](https://djism.github.io/) · [GitHub](https://github.com/djism)
