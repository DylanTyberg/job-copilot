import { useState } from 'react'
import { useApi } from '../api'
import { safeUrl } from '../lib/format'
import type { TryResult } from '../types'

const dollars = (micros: number) => `$${(micros / 1_000_000).toFixed(3)}`

/** Paste a posting, see what the agent makes of it. Nothing is saved. Good for tuning your facts and preferences. */
export function TryBox() {
  const api = useApi()
  const [url, setUrl] = useState('')
  const [text, setText] = useState('')
  const [company, setCompany] = useState('')
  const [title, setTitle] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<TryResult | null>(null)

  async function submit(event: React.FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError(null)
    setResult(null)
    try {
      setResult(await api.tryPosting({ url: url.trim(), text: text.trim(), company: company.trim(), title: title.trim() }))
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not score that posting')
    } finally {
      setBusy(false)
    }
  }

  const a = result?.assessment
  const link = result ? safeUrl(result.url) : undefined
  return (
    <details className="card trybox">
      <summary>
        <strong>Try a posting</strong>
        <span className="muted small"> · see how the agent scores any job, without saving it</span>
      </summary>
      <form className="form" onSubmit={submit}>
        <label>
          Link to the posting
          <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://boards.greenhouse.io/…" />
          <span className="hint">Greenhouse, Lever and Ashby links work best. For other sites, paste the text below.</span>
        </label>
        <label>
          …or paste the posting text
          <textarea rows={5} value={text} onChange={(e) => setText(e.target.value)} />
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
          <button className="primary" disabled={busy || (!url.trim() && text.trim().length < 40)}>
            {busy ? 'Scoring…' : 'Score it'}
          </button>
        </div>
        <p className="hint">Each try uses a little model budget (about two cents). Up to 20 a day.</p>
      </form>
      {error && <p className="error">{error}</p>}
      {result && a && (
        <div className="tryresult">
          <h3>
            {result.title || 'Untitled role'} <span className="muted small">{result.company}</span>
          </h3>
          <p>
            <strong>Fit score {a.score}</strong>
            {a.dealBreaker && <span className="badge"> deal breaker</span>}
            {a.notAPosting && <span className="badge"> not a job posting</span>}
            {link && (
              <>
                {' · '}
                <a href={link} target="_blank" rel="noopener noreferrer">
                  open posting
                </a>
              </>
            )}
          </p>
          {a.summary && <p>{a.summary}</p>}
          {a.reasons.length > 0 && (
            <ul className="reasons">
              {a.reasons.map((r, i) => (
                <li key={i}>
                  {r.text}{' '}
                  {r.factIds.map((id) => (
                    <span key={id} className="tag">
                      {result.factsShown.find((f) => f.factId === id)?.title ?? id}
                    </span>
                  ))}
                </li>
              ))}
            </ul>
          )}
          {a.concerns.length > 0 && (
            <ul className="concerns small muted">
              {a.concerns.map((c, i) => (
                <li key={i}>{c}</li>
              ))}
            </ul>
          )}
          <h4>Ranking points: {result.points}</h4>
          <p className="small muted">{result.signals.length ? result.signals.join(' · ') : 'No ranking signals matched.'}</p>
          {result.wouldBeSkipped.length > 0 ? (
            <div className="warnings">
              <strong className="small">A scan would skip this posting before scoring:</strong>
              <ul>
                {result.wouldBeSkipped.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            </div>
          ) : (
            <p className="small muted">A scan would score this posting.</p>
          )}
          <h4>Facts the agent was shown</h4>
          <p className="small muted">{result.factsShown.map((f) => f.title).join(' · ') || 'none'}</p>
          <p className="hint">This try cost about {dollars(result.costMicros)}.</p>
        </div>
      )}
    </details>
  )
}
