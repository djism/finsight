import { useEffect, useMemo, useState } from 'react'

const TABS = [
  ['overview', 'Overview'],
  ['verify', 'Verify a memo'],
  ['broke', 'What broke'],
  ['eval', 'Eval'],
  ['shipped', 'What shipped?'],
  ['methods', 'Methods'],
]
const REPO = 'https://github.com/djism/finsight'
const STAGES = [
  ['citation', 'code', 'cited passage IDs exist'],
  ['numeric', 'code', 'every number is in cited evidence'],
  ['structured', 'code', 'completion claims vs PR / ticket state'],
  ['judge', 'LLM', 'cited evidence entails the claim; quote must be verbatim'],
]
const pct = (x, d = 0) => (x == null ? '–' : `${(x * 100).toFixed(d)}%`)

export default function App() {
  const [data, setData] = useState(null)
  const [err, setErr] = useState(null)
  const [tab, setTab] = useState(() => (location.hash.slice(1) || 'overview'))
  useEffect(() => {
    fetch(`${import.meta.env.BASE_URL}data/demo.json`).then(r => r.json()).then(setData).catch(e => setErr(String(e)))
  }, [])
  useEffect(() => {
    const on = () => setTab(location.hash.slice(1) || 'overview')
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  const go = t => { location.hash = t; window.scrollTo(0, 0) }

  return (
    <>
      <div className="top">
        <div className="top-inner">
          <div className="brand">Fin<span>Sight</span> Verify<small>every claim checked against its source</small></div>
          <nav className="tabs">
            {TABS.map(([k, l], i) => (
              <button key={k} className={`tab ${tab === k ? 'on' : ''}`} onClick={() => go(k)}>
                <span className="n">{i + 1}</span>{l}
              </button>
            ))}
          </nav>
          <a className="gh" href={REPO} target="_blank" rel="noreferrer">GitHub ↗</a>
        </div>
      </div>
      <main>
        {err && <div className="loading">Could not load demo data: {err}</div>}
        {!data && !err && <div className="loading">Loading recorded run…</div>}
        {data && tab === 'overview' && <Overview d={data} go={go} />}
        {data && tab === 'verify' && <Verify d={data} />}
        {data && tab === 'broke' && <Broke d={data} />}
        {data && tab === 'eval' && <Eval d={data} />}
        {data && tab === 'shipped' && <Shipped d={data} />}
        {data && tab === 'methods' && <Methods />}
        {data && (
          <footer>
            Recorded run · v2 judge <code>{data.eval.judge_model}</code> · v1 baseline <code>{data.eval.model}</code> · evidence snapshot {data.googl.snapshot_at?.slice(0, 10)} from SEC EDGAR + NewsAPI.
            Every verdict on this page was produced by the code in <a href={REPO}>the repo</a> (<code>evals/export_demo.py</code>); nothing is hand-written.
          </footer>
        )}
      </main>
    </>
  )
}

/* ── shared ─────────────────────────────────────────────────────────────── */

function Chip({ v, children }) {
  const label = { CHECK_FAILED: 'CHECK FAILED' }[v] || v
  return <span className={`chip ${v}`}>{children || label}</span>
}

function norm(s) { return (s || '').replace(/[’]/g, "'").replace(/\s+/g, ' ') }

function Highlight({ text, quote, bad }) {
  const q = norm(quote).replace(/^…|…$/g, '').trim()
  const t = norm(text)
  if (q.length >= 6) {
    const i = t.toLowerCase().indexOf(q.toLowerCase())
    if (i >= 0) return <>{t.slice(0, i)}<mark className={bad ? 'bad' : ''}>{t.slice(i, i + q.length)}</mark>{t.slice(i + q.length)}</>
  }
  return <>{t}</>
}

function Passage({ p, quote, bad, dim }) {
  if (!p) return null
  return (
    <div className={`passage ${dim ? 'dim' : ''}`}>
      <div className="ph"><code>{p.id}</code><span className="chip src">{p.source}</span><span>{p.title}</span></div>
      <div className="body"><Highlight text={p.text} quote={quote} bad={bad} /></div>
      {p.derived_from?.length > 0 && <div className="note" style={{ marginTop: 6 }}>computed in code from {p.derived_from.join(' + ')}</div>}
    </div>
  )
}

function EvidencePanel({ cv, byId, extra }) {
  if (!cv) return <div className="card ev note">Select a claim to see how it was checked.</div>
  const ran = Object.fromEntries(cv.stages.map(s => [s.stage, s]))
  const flagged = cv.verdict !== 'SUPPORTED'
  const cites = cv.claim.cites || []
  return (
    <div className="card ev">
      <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <Chip v={cv.verdict} /><span className="note">decided by <b className="mono">{cv.decided_by}</b></span>
      </div>
      <div className="claim-text">“{cv.claim.text}”</div>
      {extra}
      <div className="section-h">Checks, in order (first failure decides)</div>
      <div className="trace">
        {STAGES.map(([name, how, what]) => {
          const s = ran[name]
          return (
            <div key={name} className={`step ${s ? s.outcome : 'notrun'}`}>
              <span className="name">{name}</span><span className="how">{how} · {what}</span>
              <div className="det">{s ? (s.detail || s.outcome) : 'not run: an earlier stage already decided'}</div>
            </div>
          )
        })}
      </div>
      <div className="section-h">Cited evidence</div>
      {cites.length === 0 && <div className="note">No citation.</div>}
      {cites.map(id => byId[id]
        ? <Passage key={id} p={byId[id]} quote={cv.evidence_passage === id ? cv.evidence_quote : null} bad={flagged} />
        : <div key={id} className="passage"><code>{id}</code> — <span style={{ color: 'var(--bad)' }}>no such passage</span></div>)}
      {cv.evidence_passage && !cites.includes(cv.evidence_passage) && byId[cv.evidence_passage] && (
        <>
          <div className="section-h">Where that number actually lives</div>
          <Passage p={byId[cv.evidence_passage]} quote={cv.evidence_quote} />
        </>
      )}
      {cv.repair && <Repair r={cv.repair} />}
    </div>
  )
}

function Repair({ r }) {
  if (r.status === 'remove') return <div className="repair"><div className="lbl">SUGGESTED FIX</div>Nothing in this claim is supported by the evidence: remove it.</div>
  if (r.status === 'verified') return (
    <div className="repair">
      <div className="lbl">SUGGESTED FIX · RE-VERIFIED <Chip v="SUPPORTED" /></div>
      “{r.text}” <span className="cite">{(r.cites || []).join(', ')}</span>
    </div>)
  return <div className="repair"><div className="lbl">SUGGESTED FIX · REJECTED BY VERIFIER</div><span className="note">The rewrite did not pass verification either, so it is not shown as a fix: “{r.text}”</span></div>
}

function Banner({ r, extra }) {
  return (
    <div className={`banner ${r.status}`}>
      <span className="s">{r.status.replace('_', ' ')}</span>
      <span className="m"><b>{r.supported}</b> of <b>{r.total_claims}</b> claims supported</span>
      <span className="m"><b>{r.flagged}</b> flagged</span>
      <span className="m"><b>{r.check_failed}</b> check failures</span>
      <span className="m">coverage <b>{pct(r.coverage)}</b></span>
      {extra}
    </div>
  )
}

function ClaimExplorer({ report, passages, sections, labels, renderExtra }) {
  const byId = useMemo(() => Object.fromEntries(passages.map(p => [p.id, p])), [passages])
  const firstFlag = report.verdicts.find(v => v.verdict !== 'SUPPORTED') || report.verdicts[0]
  const [sel, setSel] = useState(firstFlag?.claim.id)
  const cur = report.verdicts.find(v => v.claim.id === sel)
  return (
    <div className="split">
      <div className="claims">
        {sections.map(([key, title]) => {
          const vs = report.verdicts.filter(v => (v.claim.section || 'summary') === key)
          if (!vs.length) return null
          return (
            <div key={key}>
              {title && <div className="section-h">{title}</div>}
              {vs.map(v => (
                <button key={v.claim.id} className={`claim v-${v.verdict} ${sel === v.claim.id ? 'on' : ''}`} onClick={() => setSel(v.claim.id)}>
                  <div className="t">
                    {v.claim.text}
                    <div className="cites">{(v.claim.cites || []).map(c => <span className="cite" key={c}>[{c}]</span>)}
                      {labels && <span className="cite" style={{ marginLeft: 'auto' }}>label: {labels[v.claim.id]}</span>}</div>
                  </div>
                  <Chip v={v.verdict} />
                </button>
              ))}
            </div>
          )
        })}
      </div>
      <EvidencePanel cv={cur} byId={byId} extra={renderExtra && cur ? renderExtra(cur) : null} />
    </div>
  )
}

/* ── 1. overview ────────────────────────────────────────────────────────── */

function Overview({ d, go }) {
  const s = d.eval.systems
  const v1 = s.v1_as_shipped, v2 = s.v2_full
  return (
    <>
      <div className="eyebrow">FinSight v2 · verification layer</div>
      <h1>An LLM wrote it. Which sentences can you trust?</h1>
      <p className="lede">
        FinSight writes investment memos from SEC filings. v1 had a “critic” agent that gave each memo a confidence score.
        When I re-checked it, the critic was mostly <b>noise</b>: it saw less evidence than the writer (and both saw almost none),
        it flagged correct claims about as often as wrong ones, and it reported “clean” when it crashed. v2 checks every <b>claim</b> against the exact passage it cites, with code first and an LLM last,
        and is graded on a labeled set of {d.eval.dataset.n} claims.
      </p>

      <div className="grid4" style={{ marginBottom: 26 }}>
        <Stat k="Bad claims caught" from={pct(v1?.catch_rate)} v={pct(v2?.catch_rate)} d={`${d.eval.dataset.bad} planted + real errors · 95% CI ${pct(v2?.catch_ci[0])}–${pct(v2?.catch_ci[1])}`} />
        <Stat k="False alarms on good claims" from={pct(v1?.false_alarm_rate)} v={pct(v2?.false_alarm_rate)} d={`${d.eval.dataset.good} correct claims · 95% CI ${pct(v2?.false_alarm_ci[0])}–${pct(v2?.false_alarm_ci[1])}`} />
        <Stat k="Precision of flags" from={pct(v1?.precision)} v={pct(v2?.precision)} d="share of flags that point at a real error" />
        <Stat k="Silent passes on checker failure" from="yes" v="never" d="parse error → CHECK FAILED, not 0.6 confidence" />
      </div>

      <h2>How a claim gets checked</h2>
      <p className="sub">Cheap, deterministic checks run first. The LLM only answers a narrow question about passages the claim cites, and must quote them verbatim.</p>
      <div className="pipe">
        <div className="node data"><div className="h">0 · evidence</div><div className="w">code</div><p>SEC XBRL facts (one per metric × year), ratios computed in code with lineage, MD&A chunks, news. Stable IDs. The writer and checker see the identical set.</p></div>
        <div className="node code"><div className="h">1 · citation</div><div className="w">code</div><p>Every claim must cite passage IDs, and the IDs must exist. A fabricated citation fails here.</p></div>
        <div className="node code"><div className="h">2 · numbers</div><div className="w">code</div><p>Extract and normalize every quantity ($402.8B = 402,836 “in millions”). Match with tolerance implied by the claim’s own precision. Detects wrong period and wrong unit.</p></div>
        <div className="node code"><div className="h">3 · state</div><div className="w">code</div><p>“Shipped / merged / 100% rollout” vs the PR or ticket’s actual state. (Used by the “What shipped?” demo.)</p></div>
        <div className="node llm"><div className="h">4 · judge</div><div className="w">LLM · fail-closed</div><p>SUPPORTED / CONTRADICTED / NOT ENOUGH INFO on the cited passages only. Its quote is string-matched against the source.</p></div>
      </div>

      <div className="callout">
        <b>Why this matters beyond finance:</b> “What shipped?” has the same shape. An LLM summarizes commits, tickets and docs into
        a status update, and every line has to trace back to the PR, ticket or doc that proves it.{' '}
        <a href="#shipped" onClick={() => go('shipped')}>See the same verifier run on an engineering week →</a>
      </div>

      <div className="grid3">
        <Start n="2" t="Verify a memo" d="Click any claim to see each check, the cited passage, and the highlighted quote. Includes the real v1 memo re-checked." onClick={() => go('verify')} />
        <Start n="3" t="What broke" d="Three failures in the v1 critic, what each one looked like, and the fix for each." onClick={() => go('broke')} />
        <Start n="4" t="Eval" d="v1 vs v2 on the same labeled claims, with ablations, confidence intervals and every mistake v2 still makes." onClick={() => go('eval')} />
      </div>
    </>
  )
}

function Stat({ k, v, from, d }) {
  return <div className="stat"><div className="k">{k}</div><div className="v">{from && <span className="from">{from}</span>}{v}</div><div className="d">{d}</div></div>
}
function Start({ n, t, d, onClick }) {
  return <button className="card" style={{ textAlign: 'left', cursor: 'pointer', font: 'inherit', color: 'inherit' }} onClick={onClick}>
    <div className="eyebrow">{n}</div><h3>{t} →</h3><div className="note" style={{ fontSize: 13.5 }}>{d}</div></button>
}

/* ── 2. verify ──────────────────────────────────────────────────────────── */

function Verify({ d }) {
  const [mode, setMode] = useState('v2')
  const g = d.googl, L = d.legacy
  return (
    <>
      <div className="eyebrow">Alphabet Inc. · {g.filing.form} filed {g.filing.filed}</div>
      <h2>Verify a memo, claim by claim</h2>
      <p className="sub">Each claim is an atomic statement with citations. Click one to see which checks ran, what they found, and the exact source text.</p>
      <div className="seg">
        <button className={mode === 'v2' ? 'on' : ''} onClick={() => setMode('v2')}>v2 memo · grounded analyst</button>
        <button className={mode === 'v1' ? 'on' : ''} onClick={() => setMode('v1')}>v1 memo · March 2026, re-checked</button>
      </div>
      {mode === 'v2' ? (
        <>
          <Banner r={g.report} extra={<span className="m">recommendation <b>{g.recommendation}</b></span>} />
          <ClaimExplorer report={g.report} passages={g.passages} sections={[['summary', 'Summary'], ['bull', 'Bull case'], ['bear', 'Bear case']]} />
        </>
      ) : <Legacy L={L} passages={g.passages} />}
    </>
  )
}

function Legacy({ L, passages }) {
  const flaggedByV1 = new Set(L.v1_flags.map(f => f.maps_to).filter(Boolean))
  const r = L.report
  return (
    <>
      <div className="grid2" style={{ marginBottom: 16 }}>
        <div className="card">
          <div className="eyebrow" style={{ color: 'var(--bad)' }}>What v1 said</div>
          <div style={{ display: 'flex', gap: 18, alignItems: 'baseline' }}>
            <div><div className="note">confidence</div><div style={{ fontSize: 28, fontWeight: 700 }}>{pct(L.v1_confidence)}</div></div>
            <div><div className="note">flags</div><div style={{ fontSize: 28, fontWeight: 700 }}>{L.v1_flags.length}</div></div>
            <div><div className="note">recommendation</div><div style={{ fontSize: 28, fontWeight: 700 }}>{L.recommendation}</div></div>
          </div>
          <ul className="tight">{L.v1_flags.map((f, i) => <li key={i}><span className="mono">[{f.severity}]</span> {f.claim}: <i>{f.reason}</i></li>)}</ul>
          <div className="note" style={{ marginTop: 8 }}>One of the three flags (“Gross Margin=N/A”) isn’t a claim at all.</div>
        </div>
        <div className="card">
          <div className="eyebrow" style={{ color: 'var(--ok)' }}>What v2 says about the same memo</div>
          <div style={{ display: 'flex', gap: 18, alignItems: 'baseline' }}>
            <div><div className="note">supported</div><div style={{ fontSize: 28, fontWeight: 700 }}>{r.supported} / {r.total_claims}</div></div>
            <div><div className="note">flagged</div><div style={{ fontSize: 28, fontWeight: 700 }}>{r.flagged}</div></div>
            <div><div className="note">flagged by v1</div><div style={{ fontSize: 28, fontWeight: 700 }}>{flaggedByV1.size}</div></div>
          </div>
          <div className="note" style={{ marginTop: 8 }}>
            v1 claims had no citations, so v2 first <b>retrieves</b> the top-3 passages for each one with BM25, then runs the normal checks.
            One caveat: v1 never stored the news it read, so the March headlines can’t be re-checked. Price and analyst-rating claims are unsupported by anything v1 ever fetched.
          </div>
        </div>
      </div>
      <ClaimExplorer report={r} passages={passages} sections={[['summary', 'Summary (as written by v1)'], ['bull', 'Bull case'], ['bear', 'Bear case']]}
        renderExtra={cv => <div className="note" style={{ marginBottom: 6 }}>v1 critic: {flaggedByV1.has(cv.claim.id) ? <Chip v="FLAGGED">FLAGGED</Chip> : <Chip v="PASSED">NOT FLAGGED</Chip>}{' '}· citations below were retrieved by BM25, not written by v1</div>} />
    </>
  )
}

/* ── 3. what broke ─────────────────────────────────────────────────────── */

function Broke({ d }) {
  const b = d.bugs, s = d.eval.systems
  const W = ({ parts }) => (
    <div className="window">{parts.map(([w, c, t], i) => <span key={i} style={{ width: `${w}%`, background: c }}>{t}</span>)}</div>
  )
  return (
    <>
      <div className="eyebrow">Post-mortem</div>
      <h2>What broke in v1, and how I fixed it</h2>
      <p className="sub">I started from one flag (Alphabet: “the stock has pulled back almost 12%”) and asked why the critic said what it said. Pulling that thread turned up these.</p>

      <div className="broke">
        <div className="num">01</div>
        <div>
          <h3>The checker never saw the evidence, and neither did the writer</h3>
          <p className="sub" style={{ margin: 0 }}>
            The critic got <b>2,000 + 1,000</b> chars of source while the analyst got <b>4,000 + 2,000</b>, so the critic checked claims against
            text it was never shown. Worse, I then printed what that “filing text” actually was: v1 stripped HTML with a regex and kept the first 8,000 characters,
            which in an inline-XBRL filing is the hidden metadata header. <b>Neither agent ever read a sentence of the 10-Q.</b> The analyst was writing
            from 3 numbers and 5 headlines. Anything else (“pulled back 12%”, “$300 support level”) came from a headline or from the model’s memory, and v1 stored neither its evidence nor citations, so there’s no way to tell which.
          </p>
          <div className="ba">
            <div className="col before"><div className="lbl">BEFORE · v1’s exact code, re-run on today’s 10-Q</div><pre className="code">{b.v1_filing_text}</pre>
              <div className="note" style={{ marginTop: 8 }}>analyst window</div>
              <W parts={[[66, '#284055', 'filings 4,000'], [34, '#3a2f55', 'news 2,000']]} />
              <div className="note">critic window</div>
              <W parts={[[33, '#284055', 'filings 2,000'], [17, '#3a2f55', 'news 1,000'], [50, 'transparent', '  ← never seen by the checker']]} />
            </div>
            <div className="col after"><div className="lbl">AFTER · passage mdna:1 (ix:header removed, MD&A located)</div><pre className="code">{b.v2_mdna}</pre>
              <ul className="tight">
                <li>One passage per XBRL fact × fiscal year, with period + form + filing date in the text.</li>
                <li>Growth, margins, FCF <b>computed in code</b> with lineage. The LLM is told not to do arithmetic.</li>
                <li>Writer and checker receive the <b>identical</b> passage list. Claims cite passage IDs.</li>
              </ul>
            </div>
          </div>
        </div>
      </div>

      <div className="broke">
        <div className="num">02</div>
        <div>
          <h3>The checker silently skipped work, and reported it as clean</h3>
          <p className="sub" style={{ margin: 0 }}>
            The critic only saw <code>summary[:500]</code>, <code>bull_case[:300]</code>, <code>bear_case[:300]</code>; anything later was never checked but still shipped
            under the memo’s confidence score. This one was latent: the memos I measured were short enough to fit, so it didn’t cost catches
            on the eval set ({pct(s.v1_as_shipped?.coverage)} coverage). It would have the moment memos got longer. The fail-open path was worse: if the critic’s JSON
            didn’t parse, it returned <b>0.6 confidence with zero flags</b>, so a crash looked like a clean memo.
          </p>
          <div className="ba">
            <div className="col before"><div className="lbl">BEFORE · same malformed critic output</div>
              <pre className="code">{b.fail_open.raw}…</pre>
              <div className="note" style={{ margin: '8px 0 4px' }}>v1 returns:</div>
              <pre className="code">{JSON.stringify(b.fail_open.v1, null, 1)}</pre>
            </div>
            <div className="col after"><div className="lbl">AFTER · fail closed, per claim</div>
              <pre className="code">{JSON.stringify({ verdict: b.fail_open.v2.verdict, detail: b.fail_open.v2.detail }, null, 1)}</pre>
              <ul className="tight">
                <li>The unit is the <b>claim</b>, not the memo; every claim gets its own verdict, so nothing is truncated away.</li>
                <li>Any checker failure is <code>CHECK_FAILED</code> and the report becomes <code>CHECK_INCOMPLETE</code>, never “verified”.</li>
                <li><b>Coverage</b> is reported next to the score. v1’s “80% confidence” was a number the model made up; v2 reports supported / total.</li>
              </ul>
            </div>
          </div>
        </div>
      </div>

      <div className="broke">
        <div className="num">03</div>
        <div>
          <h3>Nobody had measured whether the checker was right</h3>
          <p className="sub" style={{ margin: 0 }}>
            My tests covered schemas and the JSON contract, not the critic’s judgment. I checked flags by hand on a few tickers.
            A checker that flags everything “catches” every error; a checker that flags nothing never cries wolf. You only see the truth by measuring both.
          </p>
          <div className="ba">
            <div className="col before"><div className="lbl">BEFORE</div>
              <ul className="tight">
                <li>11 unit tests: schemas, enums, DB round-trip.</li>
                <li>Zero tests of whether a flag was correct.</li>
                <li>Model pinned in code; Groq retired <code>llama-3.3-70b-versatile</code> and every run started 404-ing.</li>
              </ul>
            </div>
            <div className="col after"><div className="lbl">AFTER</div>
              <ul className="tight">
                <li><b>{d.eval.dataset.n}</b> labeled claims over 5 companies: correct claims, <b>planted errors</b> (wrong number, period, unit, citation, direction, invented stats) and real analyst output, labeled by hand.</li>
                <li>Reports catch rate <b>and</b> false-alarm rate with 95% CIs, plus ablations of each stage.</li>
                <li>LLM calls recorded and replayed, so CI re-runs the whole eval without an API key and fails if the numbers regress.</li>
                <li>Code beats model: numbers are checked deterministically before the judge sees the claim.</li>
              </ul>
            </div>
          </div>
        </div>
      </div>
    </>
  )
}

/* ── 4. eval ────────────────────────────────────────────────────────────── */

const SYS = [
  ['v1_as_shipped', 'v1 critic, as shipped', 'original prompt, truncation, evidence and fail-open parsing'],
  ['v1_full_evidence', 'v1 critic + full evidence', 'same prompt, all v2 passages, no truncation'],
  ['v2_deterministic', 'v2 · code only', 'citation + numeric + state; no LLM'],
  ['v2_judge_only', 'v2 · LLM judge only', 'citation + quote-verified judge; no numeric stage'],
  ['v2_full', 'v2 · full pipeline', 'citation → numeric → state → judge'],
  ['v2_full_lexical', 'v2 · offline (CI)', 'full pipeline with a lexical judge, no API'],
]
const CAT = {
  gold_template: 'correct, templated', analyst_good: 'correct, written by the analyst', analyst_bad: 'analyst, partially cited',
  number_perturb: 'wrong number (±8–30%)', period_swap: 'wrong period', unit_error: 'wrong unit', wrong_citation: 'true but miscited',
  fabricated_citation: 'citation id doesn’t exist', direction_flip: 'direction flipped (no numbers)',
  fabricated_stat: 'invented market statistic', unsupported_qualitative: 'unsupported qualitative',
}

function Bar({ v, ci, color }) {
  return <span className="bar"><i style={{ width: `${v * 100}%`, background: color }} />{ci && <b style={{ left: `${ci[0] * 100}%`, width: `${(ci[1] - ci[0]) * 100}%` }} />}</span>
}

function Eval({ d }) {
  const s = d.eval.systems
  const rows = d.eval.claims
  const preds = d.eval.predictions
  const [show, setShow] = useState(() => rows.some(r => r.label === 'bad' && preds.v2_full?.[r.id] && !preds.v2_full[r.id].flagged) ? 'missed' : 'fa')
  const mistakes = rows.filter(r => {
    const p = preds.v2_full?.[r.id]
    if (!p) return false
    return show === 'missed' ? (r.label === 'bad' && !p.flagged) : (r.label === 'good' && p.flagged)
  })
  const cats = Object.keys(CAT).filter(c => s.v2_full?.by_category?.[c])
  return (
    <>
      <div className="eyebrow">Eval · {d.eval.dataset.n} claims · {d.eval.dataset.good} correct / {d.eval.dataset.bad} wrong · 5 companies</div>
      <h2>Is the checker right?</h2>
      <p className="sub">Every system is graded on the same claims. Bars show the rate, white brackets the 95% Wilson interval. A good checker is high on the first column and low on the second.</p>
      <div className="card" style={{ padding: 6, marginBottom: 22 }}>
        <table>
          <thead><tr><th>system</th><th>catches bad claims ↑</th><th>false alarms on good ↓</th><th>precision</th><th>coverage</th><th>LLM</th></tr></thead>
          <tbody>
            {SYS.filter(([k]) => s[k]).map(([k, name, desc]) => (
              <tr key={k} className={k === 'v2_full' ? 'hl' : ''}>
                <td><b>{name}</b><div className="note">{desc}</div></td>
                <td className="num"><Bar v={s[k].catch_rate} ci={s[k].catch_ci} color="var(--ok)" />{pct(s[k].catch_rate)}</td>
                <td className="num"><Bar v={s[k].false_alarm_rate} ci={s[k].false_alarm_ci} color="var(--bad)" />{pct(s[k].false_alarm_rate)}</td>
                <td className="num">{pct(s[k].precision)}</td>
                <td className="num">{pct(s[k].coverage)}</td>
                <td className="num" style={{ fontSize: 11.5 }}>{s[k].model && s[k].model !== 'none' ? s[k].model.replace('openai/', '') : '—'}<div className="note">{k.startsWith('v1') ? `${s[k].llm_calls} calls` : (k === 'v2_full_lexical' || k === 'v2_deterministic' ? 'no calls' : `${s[k].judge_decisions} calls`)}</div></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="grid2">
        <div className="card" style={{ padding: 6 }}>
          <table>
            <thead><tr><th>claim type</th><th>n</th><th>v1</th><th>code only</th><th>v2 full</th></tr></thead>
            <tbody>
              {cats.map(c => {
                const good = c === 'gold_template' || c === 'analyst_good'
                const cell = k => { const x = s[k]?.by_category?.[c]; return x ? `${x.flagged}/${x.n}` : '–' }
                return <tr key={c}><td>{CAT[c]} <span className="note">{good ? '· flags = false alarms' : ''}</span></td>
                  <td className="num">{s.v2_full.by_category[c].n}</td><td className="num">{cell('v1_as_shipped')}</td>
                  <td className="num">{cell('v2_deterministic')}</td><td className="num"><b>{cell('v2_full')}</b></td></tr>
              })}
            </tbody>
          </table>
          <div className="note" style={{ padding: 10 }}>Cells are “flagged / n”. For wrong claims higher is better; for correct claims lower is better.</div>
        </div>
        <div>
          <h3>What the numbers say</h3>
          <ul className="tight" style={{ fontSize: 14 }}>
            <li><b>v1 looked strict but was mostly noise:</b> with junk evidence it flags correct claims nearly as often as wrong ones ({pct(s.v1_as_shipped?.false_alarm_rate)} false alarms, {pct(s.v1_as_shipped?.precision)} precision).</li>
                        <li><b>Code alone</b> catches {pct(s.v2_deterministic?.catch_rate)} with zero LLM calls (every wrong number, unit, period and citation), but it can’t confirm claims without numbers (“revenue increased”), so it cries wolf on those.</li>
            <li><b>Adding the judge</b> resolves the wording cases and catches the 7 partially-cited analyst claims code can’t see: {pct(s.v2_full?.catch_rate)} caught, false alarms {pct(s.v2_deterministic?.false_alarm_rate)} → {pct(s.v2_full?.false_alarm_rate)}.</li>
            <li><b>The remaining false alarms</b> are mostly hedged opinions (“may pressure margins”, “ample liquidity”) that the small judge model treats as factual. The structural fix is having the analyst put opinions in their own field, not more prompt tuning on this set.</li>
            <li><b>The offline lexical judge</b> runs in CI with no API, but at {pct(s.v2_full_lexical?.false_alarm_rate)} false alarms it’s a smoke test, not a checker.</li>
            <li>The CI gate replays recorded judge calls and fails the build if catch rate or false-alarm rate regress.</li>
          </ul>
        </div>
      </div>

      {d.iterations && <>
        <h3 style={{ marginTop: 28 }}>The eval caught a bug in my own checker</h3>
        <p className="sub" style={{ marginBottom: 10 }}>
          The first full run had a 21% false-alarm rate. Reading every false alarm showed most weren’t the model’s fault: the judge had correctly said
          SUPPORTED and quoted text stitched from <i>two</i> cited passages, and my quote check rejected it (twice: first “…” joins, then sentence joins and
          unicode dashes). Others were the judge re-arguing rounding the code had already verified, and one was a bug in my own dataset template (“rose -29%”).
          <b> Caveat:</b> these fixes were made after reading errors on this same set, so the numbers are optimistic until checked on fresh claims. The v1 baseline also ran on a larger model (gpt-oss-120b) than v2’s judge (gpt-oss-20b).
        </p>
        <div className="card" style={{ padding: 6, marginBottom: 8 }}>
          <table>
            <thead><tr><th>run</th><th>change</th><th>catch</th><th>false alarms</th><th>precision</th></tr></thead>
            <tbody>{d.iterations.map(it => <tr key={it.name}><td><b>{it.name}</b></td><td className="note">{it.change}</td>
              <td className="num">{pct(it.v2_full.catch_rate)}</td><td className="num">{pct(it.v2_full.false_alarm_rate)}</td><td className="num">{pct(it.v2_full.precision)}</td></tr>)}</tbody>
          </table>
        </div>
      </>}

      <h3 style={{ marginTop: 28 }}>Where v2 is still wrong</h3>
      <div className="seg">
        <button className={show === 'missed' ? 'on' : ''} onClick={() => setShow('missed')}>missed errors ({rows.filter(r => r.label === 'bad' && preds.v2_full?.[r.id] && !preds.v2_full[r.id].flagged).length})</button>
        <button className={show === 'fa' ? 'on' : ''} onClick={() => setShow('fa')}>false alarms ({rows.filter(r => r.label === 'good' && preds.v2_full?.[r.id]?.flagged).length})</button>
      </div>
      <div className="card" style={{ padding: 6 }}>
        <table>
          <thead><tr><th style={{ width: '42%' }}>claim</th><th>type</th><th>v2 said</th><th>why</th></tr></thead>
          <tbody>
            {mistakes.map(r => {
              const p = preds.v2_full[r.id]
              return <tr key={r.id}><td>{r.text}<div className="cite">{r.cites.join(', ')}</div>{r.note && <div className="note">label note: {r.note}</div>}</td>
                <td className="note">{CAT[r.category] || CAT[`analyst_${r.label}`]}</td><td><Chip v={p.verdict} /></td><td className="note">{p.reason}</td></tr>
            })}
            {!mistakes.length && <tr><td colSpan="4" className="note">None.</td></tr>}
          </tbody>
        </table>
      </div>
    </>
  )
}

/* ── 5. what shipped ───────────────────────────────────────────────────── */

function Shipped({ d }) {
  const S = d.shipped
  const r = S.report
  const byStage = r.verdicts.filter(v => v.verdict !== 'SUPPORTED').reduce((a, v) => ({ ...a, [v.decided_by]: (a[v.decided_by] || 0) + 1 }), {})
  return (
    <>
      <div className="eyebrow">Same verifier, different domain · synthetic sample data</div>
      <h2>“What shipped?” for a search team</h2>
      <p className="sub">
        An LLM drafted this weekly update from PRs, tickets and an OKR doc. Before it goes to leadership, every line is checked against the artifact it cites.
        The data is made up for this demo (no real eBay data). The code path is the one used for SEC filings.
      </p>
      <div className="grid2" style={{ marginBottom: 18 }}>
        <div className="slack">
          <div className="who"><div className="av">AI</div><div><b>weekly-update-bot</b> <span className="note">· {S.team} · {S.week}</span></div></div>
          <ul style={{ margin: 0, paddingLeft: 18 }}>
            {r.verdicts.map(v => <li key={v.claim.id} style={{ margin: '6px 0' }}>{v.claim.text} <Chip v={v.verdict} /></li>)}
          </ul>
        </div>
        <div className="card">
          <h3>What the verifier found</h3>
          <div style={{ display: 'flex', gap: 22, margin: '6px 0 10px' }}>
            <div><div className="note">lines</div><div style={{ fontSize: 26, fontWeight: 700 }}>{r.total_claims}</div></div>
            <div><div className="note">supported</div><div style={{ fontSize: 26, fontWeight: 700, color: 'var(--ok)' }}>{r.supported}</div></div>
            <div><div className="note">flagged</div><div style={{ fontSize: 26, fontWeight: 700, color: 'var(--warn)' }}>{r.flagged}</div></div>
            <div><div className="note">agrees with label</div><div style={{ fontSize: 26, fontWeight: 700 }}>{r.verdicts.filter(v => (v.verdict === 'SUPPORTED') === (S.labels[v.claim.id] === 'good')).length}/{r.total_claims}</div></div>
          </div>
          <ul className="tight">
            {Object.entries(byStage).map(([k, n]) => <li key={k}><b>{n}</b> caught by <code>{k}</code> {k === 'judge' ? '(LLM)' : '(code, no LLM)'}</li>)}
            <li>“Shipped” vs a PR that is still <b>OPEN</b>, or “100% rollout” vs a ticket at <b>25%</b>, is a string compare and not a model call.</li>
            <li>Each flagged line gets a rewrite that must pass the same verifier before it’s suggested.</li>
          </ul>
        </div>
      </div>
      <ClaimExplorer report={r} passages={S.passages} sections={[['update', null]]} labels={S.labels} />
      <div className="callout" style={{ marginTop: 22 }}>
        <b>How this maps to the role:</b> connect code contributions and tickets to delivery milestones (state checks + OKR doc citations);
        LLM summaries grounded in source evidence (citations + judge); polished views for engineers and leaders (this UI); and measured with
        a labeled set of real and planted mistakes, so “the summary is accurate” is a number, not a feeling.
      </div>
    </>
  )
}

/* ── 6. methods ─────────────────────────────────────────────────────────── */

function Methods() {
  const rows = [
    ['Atomic claim decomposition', 'FActScore (Min et al., 2023); Google DeepMind’s SAFE (2024) splits long answers into individual facts before checking them.', 'The analyst writes claims, not paragraphs; every claim gets its own verdict.'],
    ['Citation-required generation', 'Cited-answer products and APIs (e.g. Anthropic Citations, Vertex AI grounding) return the source span behind each statement.', 'Every claim cites passage IDs; uncited claims fail stage 1.'],
    ['Entailment / grounding check', 'NLI-style groundedness checks: Google’s AutoAIS/TRUE line of work, Vectara HHEM, AWS Bedrock contextual grounding checks, Azure groundedness detection.', '3-way judge (supported / contradicted / not enough info) on cited passages only.'],
    ['Extractive evidence verification', 'Require the evidence span itself, not just a label, so the verdict can be audited.', 'The judge must quote; the quote is string-matched against the passage.'],
    ['Deterministic + program-aided checks', 'Program-aided reasoning (PAL, Gao et al., 2022): let code do arithmetic; use rules for structured facts.', 'Numbers normalized and matched with precision-aware tolerance; derived numbers recomputed; PR/ticket state compared in code.'],
    ['Retrieve then verify, then revise', 'RARR (Gao et al., 2023): research and revise what an LM says, keeping only edits the evidence supports.', 'BM25 retrieval for uncited text; repair rewrites must pass the verifier again.'],
    ['Fail closed / abstain', 'Selective prediction: when the checker can’t decide, say so rather than guess.', 'CHECK_FAILED status; report is CHECK_INCOMPLETE, never “verified”.'],
    ['Eval-driven development', 'Labeled sets with planted faults; track precision and recall; regression-gate in CI.', `Labeled claims, 9 error types, Wilson CIs, ablations, CI gate.`],
    ['Record / replay of model calls', 'VCR-style fixtures make tests deterministic and cheap.', 'Every LLM call hashed and recorded; CI replays without an API key.'],
  ]
  return (
    <>
      <div className="eyebrow">Methods</div>
      <h2>Techniques used, and where they come from</h2>
      <p className="sub">None of this is novel; it’s the standard toolkit for grounded generation, applied end to end and measured.</p>
      <div className="card" style={{ padding: 6 }}>
        <table>
          <thead><tr><th style={{ width: '20%' }}>technique</th><th>where it comes from</th><th style={{ width: '34%' }}>in FinSight</th></tr></thead>
          <tbody>{rows.map(r => <tr key={r[0]}><td><b>{r[0]}</b></td><td className="note" style={{ fontSize: 13 }}>{r[1]}</td><td style={{ fontSize: 13.5 }}>{r[2]}</td></tr>)}</tbody>
        </table>
      </div>
      <h3 style={{ marginTop: 26 }}>What I’d do next</h3>
      <ul className="tight" style={{ fontSize: 14 }}>
        <li>Calibrate: sample N judge runs per claim and use agreement as a confidence signal (SelfCheckGPT-style), then pick thresholds on the eval set.</li>
        <li>Grow the labeled set with real reviewer corrections; track inter-annotator agreement so the labels themselves are trustworthy.</li>
        <li>Replace BM25 with hybrid retrieval (BM25 + embeddings) and measure recall@k of the right evidence passage.</li>
        <li>For engineering updates: pull state straight from the GitHub/Jira APIs and link each line to the commit, so a reviewer can click through.</li>
      </ul>
    </>
  )
}
