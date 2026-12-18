import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, useApi } from '../api'
import { safeUrl, timeAgo } from '../lib/format'
import type { Fact, Posting, PostingStatus, ScanStatus } from '../types'

const TABS: { status: PostingStatus; label: string }[] = [
  { status: 'new', label: 'New' },
  { status: 'tracked', label: 'Tracked' },
  { status: 'dismissed', label: 'Dismissed' },
]

// The scout Lambda times out after 15 minutes; a "running" status older than this is stale.
const STALE_MS = 16 * 60 * 1000

function isRunning(scan: ScanStatus | null): boolean {
  if (scan?.state !== 'running') return false
  return Date.now() - new Date(scan.startedAt).getTime() < STALE_MS
}

function tier(score: number): string {
  return score >= 80 ? 'strong' : score >= 60 ? 'ok' : 'low'
}

export function RolesPage({ onOpenPipeline }: { onOpenPipeline: () => void }) {
  const api = useApi()
  const [tab, setTab] = useState<PostingStatus>('new')
  const [postings, setPostings] = useState<Posting[] | null>(null)
  const [scan, setScan] = useState<ScanStatus | null>(null)
  const [factTitles, setFactTitles] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [minScore, setMinScore] = useState(50)
  const wasRunning = useRef(false)

  const loadPostings = useCallback(async () => {
    try {
      setPostings(await api.listPostings(tab))
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load roles')
    }
  }, [api, tab])

  useEffect(() => {
    void loadPostings()
  }, [loadPostings])

  useEffect(() => {
    api
      .listFacts()
      .then((facts: Fact[]) => setFactTitles(Object.fromEntries(facts.map((f) => [f.factId, f.title]))))
      .catch(() => undefined) // chips fall back to showing the id
  }, [api])

  // Poll while a scan is running, and reload the list when it finishes.
  const running = isRunning(scan)
  useEffect(() => {
    api.getScan().then(setScan).catch(() => undefined)
  }, [api])
  useEffect(() => {
    if (!running) return
    const timer = setInterval(() => void api.getScan().then(setScan).catch(() => undefined), 4000)
    return () => clearInterval(timer)
  }, [api, running])
  useEffect(() => {
    if (wasRunning.current && !running) void loadPostings()
    wasRunning.current = running
  }, [running, loadPostings])

  async function startScan() {
    setError(null)
    try {
      setScan(await api.startScan())
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) setScan(await api.getScan())
      else setError(e instanceof Error ? e.message : 'Could not start the scan')
    }
  }

  async function company(posting: Posting, action: 'watch' | 'ignore') {
    setError(null)
    setNotice(null)
    try {
      if (action === 'watch') {
        await api.watchCompany(posting.companyKey)
        setNotice(`${posting.company} is now on your watchlist and will be scanned every time.`)
        setPostings((list) => list?.map((p) => (p.companyKey === posting.companyKey ? { ...p, source: 'watchlist' } : p)) ?? null)
      } else {
        await api.ignoreCompany(posting.companyKey)
        setNotice(`Ignoring ${posting.company}. Its new roles were dismissed.`)
        setPostings((list) => list?.filter((p) => p.companyKey !== posting.companyKey || p.status !== 'new') ?? null)
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Action failed')
    }
  }

  async function act(posting: Posting, action: 'track' | 'dismiss' | 'restore') {
    setError(null)
    setNotice(null)
    try {
      if (action === 'track') {
        await api.trackPosting(posting.postingKey)
        setNotice(`Added ${posting.company}: ${posting.title} to your pipeline.`)
      } else if (action === 'dismiss') await api.dismissPosting(posting.postingKey)
      else await api.restorePosting(posting.postingKey)
      setPostings((list) => list?.filter((p) => p.postingKey !== posting.postingKey) ?? null)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Action failed')
    }
  }

  return (
    <section>
      <div className="card scanbar">
        <div className="grow">
          {running ? (
            <strong>Scanning your watchlist…</strong>
          ) : scan?.finishedAt ? (
            <>
              <strong>Last scan {timeAgo(scan.finishedAt)}</strong>
              <span className="muted small">
                {' '}
                · {scan.companies} companies · {scan.postingsSeen} postings read · {scan.candidates} new matches ·{' '}
                {scan.scored} scored · {scan.skipped} skipped · {scan.strong} strong
                {scan.searches > 0 && ` · ${scan.searches} searches found ${scan.newCompanies} new companies and ${scan.webResults} single postings`}
              </span>
            </>
          ) : (
            <span className="muted">No scans yet. The scout also runs once a day.</span>
          )}
        </div>
        <button className="primary" disabled={running} onClick={() => void startScan()}>
          {running ? 'Scanning…' : 'Scan now'}
        </button>
      </div>
      {scan && scan.warnings.length > 0 && !running && (
        <details className="warnings">
          <summary>
            {scan.warnings.length} note{scan.warnings.length === 1 ? '' : 's'} from the last scan
          </summary>
          <ul>
            {scan.warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </details>
      )}

      <div className="row subtabs">
        <nav className="grow">
          {TABS.map((t) => (
          <button key={t.status} className={tab === t.status ? 'tab active' : 'tab'} onClick={() => (setPostings(null), setTab(t.status))}>
            {t.label}
          </button>
        ))}
        </nav>
        <label className="inline">
          Show scores
          <select value={minScore} onChange={(e) => setMinScore(Number(e.target.value))}>
            <option value={70}>70 and up</option>
            <option value={50}>50 and up</option>
            <option value={0}>All</option>
          </select>
        </label>
      </div>

      {error && <p className="error">{error}</p>}
      {notice && (
        <p className="muted">
          {notice}{' '}
          <button className="link" onClick={onOpenPipeline}>
            Open pipeline
          </button>
        </p>
      )}
      {postings === null && !error && <p className="muted">Loading…</p>}
      {postings?.length === 0 && (
        <p className="muted empty">
          {tab === 'new'
            ? 'No new roles. Add companies under Preferences, then press Scan now.'
            : tab === 'tracked'
              ? 'Roles you track show up here and in your pipeline.'
              : 'Nothing dismissed.'}
        </p>
      )}

      {postings && postings.some((p) => p.score < minScore) && (
        <p className="muted small">
          {postings.filter((p) => p.score < minScore).length} lower-scoring roles hidden.
        </p>
      )}

      <ul className="facts">
        {postings?.filter((p) => p.score >= minScore).map((p) => {
          const link = safeUrl(p.url)
          return (
            <li key={p.postingKey} className="card posting">
              <div className="row top">
                <span className={`score ${tier(p.score)}`} title="Fit score out of 100">
                  {p.score}
                </span>
                <div className="grow">
                  <strong>{p.title}</strong>
                  {p.source !== 'watchlist' && (
                    <span className="badge" title={p.source === 'web' ? 'A single posting found by web search' : 'Found by search, not on your watchlist'}>
                      {p.source === 'web' ? 'web' : 'discovered'}
                    </span>
                  )}
                  <div className="small muted">
                    {[p.company, p.location, p.workplace, p.salary, p.postedAt ? `posted ${timeAgo(p.postedAt)}` : ''].filter(Boolean).join(' · ')}
                  </div>
                </div>
              </div>
              {p.summary && <p>{p.summary}</p>}
              {p.reasons.length > 0 && (
                <ul className="reasons">
                  {p.reasons.map((r, i) => (
                    <li key={i}>
                      {r.text}{' '}
                      {r.factIds.map((id) => (
                        <span key={id} className="tag" title={id}>
                          {factTitles[id] ?? id}
                        </span>
                      ))}
                    </li>
                  ))}
                </ul>
              )}
              {p.concerns.length > 0 && (
                <ul className="concerns small muted">
                  {p.concerns.map((c, i) => (
                    <li key={i}>{c}</li>
                  ))}
                </ul>
              )}
              <div className="row end">
                {link && (
                  <a className="button" href={link} target="_blank" rel="noopener noreferrer">
                    Open posting
                  </a>
                )}
                {p.status === 'new' && p.source === 'discovered' && (
                  <>
                    <button onClick={() => void company(p, 'ignore')} title="Stop scanning this company">
                      Ignore company
                    </button>
                    <button onClick={() => void company(p, 'watch')} title="Add this company to your watchlist">
                      Watch company
                    </button>
                  </>
                )}
                {p.status === 'new' && (
                  <>
                    <button onClick={() => void act(p, 'dismiss')}>Dismiss</button>
                    <button className="primary" onClick={() => void act(p, 'track')}>
                      Track
                    </button>
                  </>
                )}
                {p.status === 'dismissed' && <button onClick={() => void act(p, 'restore')}>Restore</button>}
                {p.status === 'tracked' && (
                  <button onClick={onOpenPipeline}>In pipeline</button>
                )}
              </div>
            </li>
          )
        })}
      </ul>
    </section>
  )
}
