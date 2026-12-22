import { useEffect, useRef, useState } from 'react'
import { ApiError, useApi } from '../api'
import { timeAgo } from '../lib/format'
import type { ScanStatus } from '../types'

// The scout Lambda times out after 15 minutes; a "running" status older than this is stale.
const STALE_MS = 16 * 60 * 1000
const usd = (micros: number) => `$${(micros / 1_000_000).toFixed(2)}`

function isRunning(scan: ScanStatus | null): boolean {
  if (scan?.state !== 'running') return false
  return Date.now() - new Date(scan.startedAt).getTime() < STALE_MS
}

/** The scan status line and the Scan now button. Calls `onFinished` when a scan that was running ends. */
export function ScanBar({ onFinished }: { onFinished: () => void }) {
  const api = useApi()
  const [scan, setScan] = useState<ScanStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const running = isRunning(scan)

  useEffect(() => {
    api.getScan().then(setScan).catch(() => undefined)
  }, [api])

  useEffect(() => {
    if (!running) return
    const timer = setInterval(() => void api.getScan().then(setScan).catch(() => undefined), 4000)
    return () => clearInterval(timer)
  }, [api, running])

  const was = useRef(false)
  const finished = useRef(onFinished)
  finished.current = onFinished
  useEffect(() => {
    if (was.current && !running) finished.current()
    was.current = running
  }, [running])

  async function start() {
    setError(null)
    try {
      setScan(await api.startScan())
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) setScan(await api.getScan())
      else setError(e instanceof Error ? e.message : 'Could not start the scan')
    }
  }

  return (
    <>
      <div className="card scanbar">
        <div className="scanstate">
          <span className={running ? 'pulsedot running' : scan?.finishedAt ? 'pulsedot' : 'pulsedot idle'} />
          <div>
            {running ? (
              <strong>Scanning your watchlist…</strong>
            ) : scan?.finishedAt ? (
              <>
                <strong>Scanned {timeAgo(scan.finishedAt)}</strong>
                <div className="small muted">The scout also runs twice a day on weekdays.</div>
              </>
            ) : (
              <span className="muted">No scans yet. The scout also runs twice a day on weekdays.</span>
            )}
          </div>
        </div>
        {scan?.finishedAt && !running && (
          <div className="stats">
            <Stat n={scan.companies} label="companies" />
            <Stat n={scan.postingsSeen} label="postings read" />
            <Stat n={scan.candidates} label="new matches" />
            <Stat n={scan.scored} label="scored" />
            <Stat n={scan.strong} label="strong" />
            <div title="Model spend this month">
              <div className="stat">
                <b>{usd(scan.monthSpentMicros)}</b>
                <span>
                  this month{scan.monthBudgetMicros > 0 ? ` of ${usd(scan.monthBudgetMicros)}` : ''} · {usd(scan.spentMicros)} this scan
                </span>
              </div>
              {scan.monthBudgetMicros > 0 && (
                <div className={scan.monthSpentMicros / scan.monthBudgetMicros > 0.8 ? 'meter hot' : 'meter'}>
                  <i style={{ width: `${Math.min(100, Math.round((scan.monthSpentMicros / scan.monthBudgetMicros) * 100))}%` }} />
                </div>
              )}
            </div>
          </div>
        )}
        <button className="primary" disabled={running} onClick={() => void start()}>
          {running ? 'Scanning…' : 'Scan now'}
        </button>
      </div>
      <div className="scanmeta">
        {scan && scan.searches > 0 && !running && (
          <span className="hint">
            {scan.searches} searches found {scan.newCompanies} new companies and {scan.webResults} single postings
            {scan.skipped > 0 && ` · ${scan.skipped} roles skipped after reading`}
          </span>
        )}
        {error && <span className="error small">{error}</span>}
        {scan?.funnel && !running && <Funnel scan={scan} />}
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
      </div>
    </>
  )
}

function Stat({ n, label }: { n: number; label: string }) {
  return (
    <div className="stat">
      <b>{n.toLocaleString()}</b>
      <span>{label}</span>
    </div>
  )
}

const DROPPED: { key: string; label: string; hint: string }[] = [
  { key: 'location', label: 'Wrong place', hint: 'Most common locations dropped. If one of these is really your area, add it to Locations.' },
  { key: 'age', label: 'Too old', hint: '' },
  { key: 'title', label: 'Title not a fit', hint: 'Most common titles dropped, in the right place and fresh enough.' },
  { key: 'avoid', label: 'Skip-title word', hint: 'Most common titles dropped by your skip-title words.' },
  { key: 'seen', label: 'Already seen', hint: '' },
]

/** Where the postings read in the last scan went, so a missing role can be traced to the filter that dropped it. */
function Funnel({ scan }: { scan: ScanStatus }) {
  const funnel = scan.funnel ?? {}
  const dropped = scan.dropped ?? {}
  return (
    <details className="warnings">
      <summary>Where the {scan.postingsSeen.toLocaleString()} postings went</summary>
      <ul>
        {DROPPED.map(({ key, label, hint }) => (
          <li key={key}>
            <strong>{(funnel[key] ?? 0).toLocaleString()}</strong> {label.toLowerCase()}
            {(dropped[key]?.length ?? 0) > 0 && (
              <div className="small muted">
                {hint} {dropped[key].join(' · ')}
              </div>
            )}
          </li>
        ))}
        {(funnel.alerts ?? 0) > 0 && (
          <li>
            <strong>{(funnel.alerts ?? 0).toLocaleString()}</strong> roles from job-alert emails: {funnel.alerts_on_boards ?? 0} already on boards you scan,{' '}
            {funnel.alerts_dropped ?? 0} dropped by the free filters, {funnel.alerts_new ?? 0} new
          </li>
        )}
        {(funnel.adzuna ?? 0) > 0 && (
          <li>
            <strong>{(funnel.adzuna ?? 0).toLocaleString()}</strong> roles from Adzuna: {funnel.adzuna_on_boards ?? 0} already known or on boards you scan,{' '}
            {funnel.adzuna_dropped ?? 0} dropped by the free filters, {funnel.adzuna_new ?? 0} new
          </li>
        )}
        {(funnel.alerts_new ?? 0) + (funnel.adzuna_new ?? 0) + (funnel.queue_web ?? 0) > 0 && (
          <li>
            Scoring slots: <strong>{funnel.queue_boards ?? 0}</strong> from company boards,{' '}
            <strong>{funnel.queue_alerts ?? 0}</strong> from job alerts, <strong>{funnel.queue_adzuna ?? 0}</strong> from Adzuna and{' '}
            <strong>{funnel.queue_web ?? 0}</strong> from web search
          </li>
        )}
        {((funnel.level_rules ?? 0) + (funnel.level_model ?? 0) + (funnel.level_cached ?? 0)) > 0 && (
          <li>
            Entry-level check: <strong>{funnel.level_open ?? 0}</strong> roles welcome new grads and{' '}
            <strong>{funnel.level_closed ?? 0}</strong> ask for years of experience ({funnel.level_cached ?? 0} remembered,{' '}
            {funnel.level_rules ?? 0} settled by phrases and years, {funnel.level_model ?? 0} by the model
            {(funnel.level_unread ?? 0) + (funnel.level_unclear ?? 0) > 0 &&
              `; ${(funnel.level_unread ?? 0) + (funnel.level_unclear ?? 0)} not checked yet`})
          </li>
        )}
        {(funnel.queue_companies ?? 0) > 0 && (
          <li>
            Chosen for scoring from <strong>{funnel.queue_companies}</strong> companies (their best roles first; the rest wait for later scans)
          </li>
        )}
        <li>
          <strong>{scan.candidates.toLocaleString()}</strong> new matches, of which {scan.scored} were scored and {scan.skipped} skipped after reading
        </li>
      </ul>
    </details>
  )
}
