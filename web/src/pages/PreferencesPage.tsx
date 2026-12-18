import { useEffect, useState } from 'react'
import { useApi } from '../api'
import { ATS_OPTIONS, REMOTE_OPTIONS } from '../types'
import type { Ats, DiscoveredCompany, Preferences, RemotePreference, WatchCompany } from '../types'
import { safeUrl } from '../lib/format'

const lines = (raw: string) =>
  raw
    .split('\n')
    .map((l) => l.trim())
    .filter(Boolean)

export function PreferencesPage() {
  const api = useApi()
  const [prefs, setPrefs] = useState<Preferences | null>(null)
  const [roles, setRoles] = useState('')
  const [locations, setLocations] = useState('')
  const [dealBreakers, setDealBreakers] = useState('')
  const [avoid, setAvoid] = useState('')
  const [keywords, setKeywords] = useState('')
  const [discovered, setDiscovered] = useState<DiscoveredCompany[]>([])
  const [error, setError] = useState<string | null>(null)
  const [status, setStatus] = useState<'idle' | 'saving' | 'saved'>('idle')

  useEffect(() => {
    api
      .getPreferences()
      .then((p) => {
        setPrefs(p)
        setRoles(p.targetRoles.join('\n'))
        setLocations(p.locations.join('\n'))
        setDealBreakers(p.dealBreakers.join('\n'))
        setAvoid(p.avoidTitleWords.join('\n'))
        setKeywords(p.discoveryKeywords.join('\n'))
      })
      .catch((e: Error) => setError(e.message))
    api.listDiscovered().then(setDiscovered).catch(() => undefined)
  }, [api])

  if (!prefs) return error ? <p className="error">{error}</p> : <p className="muted">Loading…</p>

  const patch = (changes: Partial<Preferences>) => {
    setStatus('idle')
    setPrefs({ ...prefs, ...changes })
  }

  const updateCompany = (index: number, changes: Partial<WatchCompany>) =>
    patch({ watchlist: prefs.watchlist.map((c, i) => (i === index ? { ...c, ...changes } : c)) })

  async function changeCompany(key: string, action: 'watch' | 'ignore' | 'restore') {
    setError(null)
    try {
      const updated =
        action === 'watch' ? await api.watchCompany(key) : action === 'ignore' ? await api.ignoreCompany(key) : await api.restoreCompany(key)
      setDiscovered((list) => list.map((c) => (c.companyKey === key ? updated : c)))
      if (action === 'watch') {
        // Refresh only the watchlist so unsaved edits elsewhere in the form are kept.
        const fresh = await api.getPreferences()
        setPrefs((current) => (current ? { ...current, watchlist: fresh.watchlist } : current))
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Action failed')
    }
  }

  async function save(event: React.FormEvent) {
    event.preventDefault()
    if (!prefs) return
    setError(null)
    setStatus('saving')
    try {
      const saved = await api.savePreferences({
        ...prefs,
        targetRoles: lines(roles),
        locations: lines(locations),
        dealBreakers: lines(dealBreakers),
        avoidTitleWords: lines(avoid),
        discoveryKeywords: lines(keywords),
        watchlist: prefs.watchlist.filter((c) => c.name.trim()),
      })
      setPrefs(saved)
      setStatus('saved')
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save')
      setStatus('idle')
    }
  }

  return (
    <form className="card form" onSubmit={save}>
      <h2>What you're looking for</h2>
      <div className="row">
        <label className="grow">
          Target roles (one per line)
          <textarea rows={4} value={roles} onChange={(e) => (setStatus('idle'), setRoles(e.target.value))} />
        </label>
        <label className="grow">
          Locations (one per line; the city before the comma is matched)
          <textarea rows={4} value={locations} onChange={(e) => (setStatus('idle'), setLocations(e.target.value))} />
        </label>
      </div>
      <div className="row">
        <label>
          Remote
          <select
            value={prefs.remotePreference}
            onChange={(e) => patch({ remotePreference: e.target.value as RemotePreference })}
          >
            {REMOTE_OPTIONS.map((o) => (
              <option key={o}>{o}</option>
            ))}
          </select>
        </label>
        <label>
          Minimum salary (USD)
          <input
            type="number"
            min={0}
            max={10000000}
            step={1000}
            value={prefs.minSalary ?? ''}
            onChange={(e) => patch({ minSalary: e.target.value === '' ? null : Number(e.target.value) })}
          />
        </label>
        <label>
          Max years required
          <input
            type="number"
            min={0}
            max={30}
            value={prefs.maxYearsExperience ?? ''}
            placeholder="no limit"
            onChange={(e) => patch({ maxYearsExperience: e.target.value === '' ? null : Number(e.target.value) })}
          />
        </label>
        <label>
          Max posting age (days)
          <input
            type="number"
            min={1}
            max={365}
            value={prefs.maxPostingAgeDays ?? ''}
            placeholder="no limit"
            onChange={(e) => patch({ maxPostingAgeDays: e.target.value === '' ? null : Number(e.target.value) })}
          />
        </label>
        <label className="grow">
          Deal breakers (one per line)
          <textarea
            rows={3}
            value={dealBreakers}
            onChange={(e) => (setStatus('idle'), setDealBreakers(e.target.value))}
          />
        </label>
      </div>

      <label>
        Skip titles containing (one per line)
        <textarea
          rows={3}
          value={avoid}
          placeholder={'senior\nstaff\nprincipal\nmanager'}
          onChange={(e) => (setStatus('idle'), setAvoid(e.target.value))}
        />
        <span className="hint">These roles are dropped before scoring, which saves model calls.</span>
      </label>

      <h2>Companies to watch</h2>
      <p className="hint">
        The daily scout reads these public job boards. The board token is the last part of the board URL, like{' '}
        <code>boards.greenhouse.io/<b>stripe</b></code>.
      </p>
      {prefs.watchlist.map((company, i) => (
        <div className="row" key={i}>
          <input
            className="grow"
            placeholder="Company"
            value={company.name}
            onChange={(e) => updateCompany(i, { name: e.target.value })}
          />
          <select value={company.ats} onChange={(e) => updateCompany(i, { ats: e.target.value as Ats })}>
            {ATS_OPTIONS.map((o) => (
              <option key={o}>{o}</option>
            ))}
          </select>
          <input
            className="grow"
            placeholder="Board token"
            value={company.boardToken}
            onChange={(e) => updateCompany(i, { boardToken: e.target.value })}
          />
          <button type="button" className="danger" onClick={() => patch({ watchlist: prefs.watchlist.filter((_, j) => j !== i) })}>
            Remove
          </button>
        </div>
      ))}
      <div>
        <button
          type="button"
          onClick={() => patch({ watchlist: [...prefs.watchlist, { name: '', ats: 'greenhouse', boardToken: '' }] })}
          disabled={prefs.watchlist.length >= 100}
        >
          Add company
        </button>
      </div>

      <label>
        Discovery search words (one per line)
        <textarea
          rows={3}
          value={keywords}
          placeholder={'entry level\nnew grad\nstartup'}
          onChange={(e) => (setStatus('idle'), setKeywords(e.target.value))}
        />
        <span className="hint">
          Each word adds a variant of every search for companies and postings you haven't listed. More words find
          more, and use more of your Tavily credits.
        </span>
      </label>

      <label>
        Notes for the agents
        <textarea
          rows={4}
          maxLength={2000}
          value={prefs.notes}
          placeholder="Anything else that should shape which roles get flagged."
          onChange={(e) => patch({ notes: e.target.value })}
        />
      </label>

      {error && <p className="error">{error}</p>}
      <div className="row end">
        {status === 'saved' && <span className="muted small">Saved</span>}
        <button className="primary" disabled={status === 'saving'}>
          {status === 'saving' ? 'Saving…' : 'Save preferences'}
        </button>
      </div>
      {discovered.length > 0 && (
        <>
          <h2>Found by search ({discovered.length})</h2>
          <p className="hint">
            Active companies are scanned every time. Watch moves one to your watchlist above. Ignore stops
            scanning it.
          </p>
          <ul className="plain">
            {discovered.map((c) => {
              const sample = safeUrl(c.sampleUrl)
              return (
                <li key={c.companyKey} className="row">
                  <span className="grow">
                    <strong>{c.name}</strong> <span className="badge">{c.ats}</span>{' '}
                    <span className="muted small">
                      {c.status}
                      {c.note && ` (${c.note})`} · seen {c.hits}×
                      {sample && (
                        <>
                          {' · '}
                          <a href={sample} target="_blank" rel="noopener noreferrer">
                            example posting
                          </a>
                        </>
                      )}
                    </span>
                  </span>
                  {c.status === 'active' && (
                    <>
                      <button type="button" onClick={() => void changeCompany(c.companyKey, 'ignore')}>Ignore</button>
                      <button type="button" onClick={() => void changeCompany(c.companyKey, 'watch')}>Watch</button>
                    </>
                  )}
                  {c.status === 'ignored' && (
                    <button type="button" onClick={() => void changeCompany(c.companyKey, 'restore')}>Restore</button>
                  )}
                </li>
              )
            })}
          </ul>
        </>
      )}
    </form>
  )
}
