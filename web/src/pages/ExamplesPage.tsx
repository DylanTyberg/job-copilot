import { useCallback, useEffect, useMemo, useState } from 'react'
import { useApi } from '../api'
import { agreement, PASS, WANT } from '../lib/agreement'

// Real postings are a few thousand characters. Below this, the page was probably not read in full.
const THIN_TEXT = 600
import { safeUrl, timeAgo } from '../lib/format'
import type { Example } from '../types'

const tier = (score: number) => (score >= 80 ? 'strong' : score >= 60 ? 'ok' : 'low')
const gapOf = (e: Example) => (e.modelScore === null ? 0 : e.modelScore - e.yourScore)
const CONCURRENCY = 3

type Order = 'gap' | 'newest'

/** Postings you found and scored yourself, next to the agent's score for each. The gap is what to tune. */
export function ExamplesPage() {
  const api = useApi()
  const [examples, setExamples] = useState<Example[]>([])
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [order, setOrder] = useState<Order>('gap')
  const [open, setOpen] = useState<string | undefined>()
  const [progress, setProgress] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      setExamples(await api.listExamples())
      setLoaded(true)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load your examples')
    }
  }, [api])
  useEffect(() => {
    void load()
  }, [load])

  const replace = (updated: Example) => setExamples((l) => l.map((x) => (x.exampleId === updated.exampleId ? updated : x)))
  const stats = useMemo(() => agreement(examples), [examples])
  const shown = useMemo(() => {
    const list = [...examples]
    if (order === 'gap') list.sort((a, b) => Math.abs(gapOf(b)) - Math.abs(gapOf(a)) || b.createdAt.localeCompare(a.createdAt))
    return list
  }, [examples, order])

  async function rescoreAll() {
    setError(null)
    const queue = [...examples]
    let done = 0
    setProgress(`0 of ${queue.length}`)
    const worker = async () => {
      for (let next = queue.shift(); next; next = queue.shift()) {
        try {
          replace(await api.rescoreExample(next.exampleId))
        } catch (e) {
          setError(e instanceof Error ? e.message : 'A rescore failed')
          queue.length = 0
        }
        done++
        setProgress(`${done} of ${examples.length}`)
      }
    }
    await Promise.all(Array.from({ length: CONCURRENCY }, worker))
    setProgress(null)
  }

  return (
    <section>
      <h2>Examples</h2>
      <p className="muted">
        Roles you found and judged yourself, on any job site. Score each as you would: 90 means apply today, 50 means maybe, 20 means no. The
        agent scores them too, and the gap shows where it disagrees with you.
      </p>

      <AddForm
        onAdded={(e) => {
          setExamples((l) => [e, ...l])
          setOpen(e.exampleId)
        }}
      />
      {error && <p className="error">{error}</p>}

      {stats.scored > 0 && <Summary stats={stats} />}

      <div className="row toolbar" style={{ marginTop: '1rem' }}>
        <span className="grow muted small">{examples.length} example{examples.length === 1 ? '' : 's'}</span>
        <label className="inline">
          Order
          <select value={order} onChange={(e) => setOrder(e.target.value as Order)}>
            <option value="gap">Biggest disagreement first</option>
            <option value="newest">Newest first</option>
          </select>
        </label>
        <button disabled={progress !== null || examples.length === 0} onClick={() => void rescoreAll()} title="Score every example again with your current preferences and facts. Costs a little model budget each.">
          {progress ? `Rescoring ${progress}…` : 'Rescore all'}
        </button>
      </div>

      {!loaded && !error && <p className="muted">Loading…</p>}
      {loaded && examples.length === 0 && <p className="muted empty">No examples yet. Add the first one above.</p>}
      <ul className="plain">
        {shown.map((e) => (
          <ExampleRow
            key={e.exampleId}
            e={e}
            open={open === e.exampleId}
            onToggle={() => setOpen(open === e.exampleId ? undefined : e.exampleId)}
            onChange={replace}
            onDeleted={() => setExamples((l) => l.filter((x) => x.exampleId !== e.exampleId))}
            onError={setError}
          />
        ))}
      </ul>
    </section>
  )
}

function Summary({ stats }: { stats: ReturnType<typeof agreement> }) {
  const pct = (n: number, d: number) => (d ? `${n} of ${d}` : 'none yet')
  const lean = stats.bias <= -5 ? 'harsher than you' : stats.bias >= 5 ? 'more generous than you' : 'about as generous as you'
  return (
    <div className="card" style={{ marginTop: '1rem' }}>
      <strong>How the agent compares with you</strong>
      <ul>
        <li>
          Within 15 points of your score: <strong>{stats.withinFifteen} of {stats.scored}</strong> (average gap {stats.meanGap.toFixed(0)} points, {lean})
        </li>
        <li>
          Roles you scored {WANT}+ that the agent also scored {WANT}+: <strong>{pct(stats.wants.agentAgrees, stats.wants.total)}</strong>
        </li>
        <li>
          Roles you scored under {PASS} that the agent also scored under {PASS}: <strong>{pct(stats.passes.agentAgrees, stats.passes.total)}</strong>
        </li>
        {stats.ordering !== null && (
          <li>
            Puts your roles in the same order as you: <strong>{Math.round(stats.ordering * 100)}%</strong> of pairs
          </li>
        )}
        {stats.droppedWants > 0 && (
          <li>
            <strong>{stats.droppedWants}</strong> of the roles you want would be dropped by a scan's free filters before the agent ever saw them.
            Open them to see which filter.
          </li>
        )}
      </ul>
    </div>
  )
}

const toLines = (points: string[]) => points.join('\n')
const fromLines = (text: string) => text.split('\n').map((line) => line.trim()).filter(Boolean)

/** Your reasons for a score, tagged: what is good about the role and what is bad about it. One point per line. */
function Points({ pros, cons, onPros, onCons }: { pros: string; cons: string; onPros: (v: string) => void; onCons: (v: string) => void }) {
  return (
    <div className="points">
      <label className="pro">
        <span>＋ Good about it (one per line)</span>
        <textarea rows={3} value={pros} onChange={(x) => onPros(x.target.value)} placeholder={'Small team\nAWS stack\nJunior friendly'} />
      </label>
      <label className="con">
        <span>－ Bad about it (one per line)</span>
        <textarea rows={3} value={cons} onChange={(x) => onCons(x.target.value)} placeholder={'Onsite five days\nNo mentorship mentioned'} />
      </label>
    </div>
  )
}

function AddForm({ onAdded }: { onAdded: (e: Example) => void }) {
  const api = useApi()
  const [url, setUrl] = useState('')
  const [text, setText] = useState('')
  const [company, setCompany] = useState('')
  const [title, setTitle] = useState('')
  const [score, setScore] = useState(70)
  const [pros, setPros] = useState('')
  const [cons, setCons] = useState('')
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function submit(event: React.FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const added = await api.addExample({ url: url.trim(), text: text.trim(), company: company.trim(), title: title.trim(), yourScore: score, pros: fromLines(pros), cons: fromLines(cons), note: note.trim() })
      onAdded(added)
      setUrl('')
      setText('')
      setCompany('')
      setTitle('')
      setPros('')
      setCons('')
      setNote('')
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not add that posting')
    } finally {
      setBusy(false)
    }
  }

  return (
    <details className="card" open>
      <summary>
        <strong>Add an example</strong>
      </summary>
      <form className="form" onSubmit={(e) => void submit(e)}>
        <label>
          Link to the posting
          <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://boards.greenhouse.io/…" />
        </label>
        <label>
          …or paste the posting text
          <textarea rows={4} value={text} onChange={(e) => setText(e.target.value)} />
          <span className="hint">
            Greenhouse, Lever, Ashby, Workable and SmartRecruiters links fill in the title and place. Other sites: paste the text. Giving both is fine: the
            pasted text is what gets scored and kept, and the link is only used for the details and to open the posting later.
          </span>
        </label>
        <div className="row">
          <label className="grow">
            Company (optional)
            <input value={company} onChange={(e) => setCompany(e.target.value)} maxLength={120} />
          </label>
          <label className="grow">
            Title (optional)
            <input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={160} />
          </label>
        </div>
        <Points pros={pros} cons={cons} onPros={setPros} onCons={setCons} />
        <div className="row">
          <label>
            Your score (0-100)
            <input type="number" min={0} max={100} value={score} onChange={(e) => setScore(Math.max(0, Math.min(100, Number(e.target.value) || 0)))} style={{ width: '6rem' }} />
          </label>
          <label className="grow">
            Anything else (optional)
            <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={300} placeholder="Found on a friend's referral list" />
          </label>
          <button className="primary" disabled={busy || (!url.trim() && text.trim().length < 40)}>
            {busy ? 'Scoring…' : 'Add and score'}
          </button>
        </div>
        <p className="hint">The agent scores it once when you add it, about two cents each.</p>
      </form>
      {error && <p className="error">{error}</p>}
    </details>
  )
}

function ExampleRow({ e, open, onToggle, onChange, onDeleted, onError }: {
  e: Example
  open: boolean
  onToggle: () => void
  onChange: (e: Example) => void
  onDeleted: () => void
  onError: (message: string) => void
}) {
  const api = useApi()
  const [score, setScore] = useState(e.yourScore)
  const [pros, setPros] = useState(toLines(e.pros))
  const [cons, setCons] = useState(toLines(e.cons))
  const [note, setNote] = useState(e.note)
  const [busy, setBusy] = useState(false)
  const gap = gapOf(e)
  const link = safeUrl(e.url)
  const dirty = score !== e.yourScore || note !== e.note || fromLines(pros).join('\n') !== e.pros.join('\n') || fromLines(cons).join('\n') !== e.cons.join('\n')

  async function run(work: () => Promise<void>) {
    setBusy(true)
    try {
      await work()
    } catch (error) {
      onError(error instanceof Error ? error.message : 'That did not work')
    } finally {
      setBusy(false)
    }
  }

  return (
    <li className="card exrow">
      <div className="row top" onClick={onToggle} style={{ cursor: 'pointer' }}>
        <div className="scorepair">
          <span className={`score ${tier(e.yourScore)}`} title="Your score">{e.yourScore}</span>
          <span className="muted small">you</span>
        </div>
        <div className="scorepair">
          {e.modelScore === null ? <span className="score">–</span> : <span className={`score ${tier(e.modelScore)}`} title="The agent's score">{e.modelScore}</span>}
          <span className="muted small">agent</span>
        </div>
        <div className="grow">
          <strong>{e.title || 'Untitled role'}</strong>
          <div className="small muted">{[e.company, e.location, e.workplace].filter(Boolean).join(' · ')}</div>
          {(e.pros.length > 0 || e.cons.length > 0) && (
            <div className="small tagged">
              {e.pros.length > 0 && <span className="pro">＋ {e.pros.join(' · ')}</span>}
              {e.cons.length > 0 && <span className="con">－ {e.cons.join(' · ')}</span>}
            </div>
          )}
          {e.note && <div className="small">“{e.note}”</div>}
        </div>
        {e.modelScore !== null && Math.abs(gap) > 15 && (
          <span className="badge" title="Difference between the agent's score and yours">
            agent {gap > 0 ? 'higher' : 'lower'} by {Math.abs(gap)}
          </span>
        )}
        {e.textLength < THIN_TEXT && (
          <span className="badge warn" title="Only a little of the posting was saved, so the agent scored this from very little. Delete it and add it again with the full description pasted in.">
            short text ({e.textLength.toLocaleString()} characters)
          </span>
        )}
        {e.yourScore >= WANT && e.wouldBeSkipped.length > 0 && <span className="badge" title="A scan would drop this before scoring">filtered out</span>}
      </div>

      {open && (
        <div className="exdetail">
          {e.wouldBeSkipped.length > 0 && (
            <div>
              <strong>A scan would skip this for free:</strong>
              <ul>
                {e.wouldBeSkipped.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            </div>
          )}
          {e.modelSummary && <p>{e.modelSummary}</p>}
          {e.modelReasons.length > 0 && (
            <ul>
              {e.modelReasons.map((r) => (
                <li key={r.text}>{r.text}</li>
              ))}
            </ul>
          )}
          {e.modelConcerns.length > 0 && (
            <>
              <strong>Concerns the agent raised</strong>
              <ul>
                {e.modelConcerns.map((c) => (
                  <li key={c}>{c}</li>
                ))}
              </ul>
            </>
          )}
          <Points pros={pros} cons={cons} onPros={setPros} onCons={setCons} />
          <div className="row">
            <label>
              Your score
              <input type="number" min={0} max={100} value={score} onChange={(x) => setScore(Math.max(0, Math.min(100, Number(x.target.value) || 0)))} style={{ width: '6rem' }} />
            </label>
            <label className="grow">
              Anything else
              <input value={note} maxLength={300} onChange={(x) => setNote(x.target.value)} />
            </label>
            <button disabled={!dirty || busy} onClick={() => void run(async () => onChange(await api.updateExample(e.exampleId, { yourScore: score, pros: fromLines(pros), cons: fromLines(cons), note })))}>
              Save
            </button>
          </div>
          <div className="row end">
            <span className="small muted grow">
              {e.scoredAt ? `Agent scored ${timeAgo(e.scoredAt)}` : ''}
              {link && (
                <>
                  {' · '}
                  <a href={link} target="_blank" rel="noopener noreferrer">open posting</a>
                </>
              )}
            </span>
            <button disabled={busy} onClick={() => void run(async () => onChange(await api.rescoreExample(e.exampleId)))}>Rescore</button>
            <button
              className="danger"
              disabled={busy}
              onClick={() => {
                if (!window.confirm(`Delete the example ${e.company}: ${e.title}?`)) return
                void run(async () => {
                  await api.deleteExample(e.exampleId)
                  onDeleted()
                })
              }}
            >
              Delete
            </button>
          </div>
        </div>
      )}
    </li>
  )
}
