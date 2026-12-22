import { useEffect, useState } from 'react'
import { useApi } from '../api'
import { ATS_OPTIONS, REMOTE_OPTIONS } from '../types'
import type { Ats, DiscoveredCompany, Preferences, RemotePreference, WatchCompany, Weights } from '../types'
import { safeUrl } from '../lib/format'

type NumericWeight = Exclude<keyof Weights, 'titleBoosts'>

// Matches MAX_WATCHLIST in backend/app/models.py.
const MAX_WATCHLIST = 1000

const WEIGHT_FIELDS: [NumericWeight, string][] = [
  ['targetRole', 'First target role'],
  ['mustHaveEach', 'Each must-have'],
  ['mustHaveMax', 'Must-have cap'],
  ['niceToHaveEach', 'Each nice-to-have'],
  ['niceToHaveMax', 'Nice-to-have cap'],
  ['posted2Days', 'Posted in 2 days'],
  ['posted4Days', 'Posted in 4 days'],
  ['older60Days', 'Posted over 60 days ago (points lost)'],
  ['older120Days', 'Posted over 120 days ago (points lost)'],
  ['watchlist', 'On your watchlist'],
  ['levelOpen', 'Welcomes new grads (from the description)'],
  ['levelClosed', 'Asks for years of experience (from the description)'],
]

const lines = (raw: string) =>
  raw
    .split('\n')
    .map((l) => l.trim())
    .filter(Boolean)

type DiscoveredAction = 'watch' | 'ignore' | 'restore'

function DiscoveredRows({ items, onChange }: { items: DiscoveredCompany[]; onChange: (key: string, action: DiscoveredAction) => Promise<void> }) {
  return (
    <ul className="plain">
      {items.map((c) => {
        const sample = safeUrl(c.sampleUrl)
        return (
          <li key={c.companyKey} className="row">
            <span className="grow">
              <strong>{c.name}</strong> <span className="badge">{c.ats}</span>{' '}
              <span className="muted small">
                {c.status}
                {c.note && ` (${c.note})`} · {c.origin === 'harvest' ? `${c.hits} fitting role${c.hits === 1 ? '' : 's'}` : `seen ${c.hits}×`}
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
                <button type="button" onClick={() => void onChange(c.companyKey, 'ignore')}>Ignore</button>
                <button type="button" onClick={() => void onChange(c.companyKey, 'watch')}>Watch</button>
              </>
            )}
            {c.status === 'ignored' && (
              <button type="button" onClick={() => void onChange(c.companyKey, 'restore')}>Restore</button>
            )}
          </li>
        )
      })}
    </ul>
  )
}

export function PreferencesPage() {
  const api = useApi()
  const [prefs, setPrefs] = useState<Preferences | null>(null)
  const [roles, setRoles] = useState('')
  const [locations, setLocations] = useState('')
  const [dealBreakers, setDealBreakers] = useState('')
  const [avoid, setAvoid] = useState('')
  const [keywords, setKeywords] = useState('')
  const [mustHave, setMustHave] = useState('')
  const [niceToHave, setNiceToHave] = useState('')
  const [avoidKeywords, setAvoidKeywords] = useState('')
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
        setMustHave(p.mustHave.join('\n'))
        setNiceToHave(p.niceToHave.join('\n'))
        setAvoidKeywords(p.avoidKeywords.join('\n'))
      })
      .catch((e: Error) => setError(e.message))
    api.listDiscovered().then(setDiscovered).catch(() => undefined)
  }, [api])

  if (!prefs) return error ? <p className="error">{error}</p> : <p className="muted">Loading…</p>

  const patch = (changes: Partial<Preferences>) => {
    setStatus('idle')
    setPrefs({ ...prefs, ...changes })
  }

  const searchFound = discovered.filter((c) => c.origin !== 'harvest')
  const harvested = discovered.filter((c) => c.origin === 'harvest')

  const setWeights = (changes: Partial<Weights>) => patch({ weights: { ...prefs.weights, ...changes } })
  const setBoost = (index: number, changes: Partial<{ word: string; points: number }>) =>
    setWeights({ titleBoosts: prefs.weights.titleBoosts.map((b, i) => (i === index ? { ...b, ...changes } : b)) })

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
        mustHave: lines(mustHave),
        niceToHave: lines(niceToHave),
        avoidKeywords: lines(avoidKeywords),
        weights: {
          ...prefs.weights,
          titleBoosts: prefs.weights.titleBoosts.filter((b) => b.word.trim()),
        },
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
          Target roles (one per line, top choice first)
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
          Drop postings older than (days)
          <input
            type="number"
            min={1}
            max={365}
            value={prefs.maxPostingAgeDays ?? ''}
            placeholder="no limit"
            title="Old postings also lose ranking points. Titles that name an early-career program are never dropped for age."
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
      <label className="inline">
        <input type="checkbox" checked={prefs.broadTitles} onChange={(e) => patch({ broadTitles: e.target.checked })} />
        Also consider other software titles, like "Member of Technical Staff" or "Developer, Platform"
      </label>
      <span className="hint">
        Off: a title must contain every word of one of your target roles. On: other software titles are kept too, ranked lower.
      </span>

      <h2>How roles are ranked</h2>
      <p className="hint">
        Before any model call, every matching posting earns points. The postings with the most points are scored
        first, so a limited budget goes to the likeliest fits. Fit scores shown on the Jobs page still come from
        the model.
      </p>
      <label>
        About you, in a few sentences (sent with every scoring call)
        <textarea
          rows={3}
          maxLength={800}
          value={prefs.profile}
          placeholder="Your level, years of experience and strongest areas. Keep it factual."
          onChange={(e) => patch({ profile: e.target.value })}
        />
      </label>
      <div className="row">
        <label className="grow">
          Must-have technologies (one per line)
          <textarea rows={4} value={mustHave} placeholder={'AWS\nTypeScript\nPython'} onChange={(e) => (setStatus('idle'), setMustHave(e.target.value))} />
          <span className="hint">Each one found in a posting adds points.</span>
        </label>
        <label className="grow">
          Nice-to-have (one per line)
          <textarea rows={4} value={niceToHave} onChange={(e) => (setStatus('idle'), setNiceToHave(e.target.value))} />
          <span className="hint">Smaller bonus.</span>
        </label>
        <label className="grow">
          Skip if the posting mentions (one per line)
          <textarea rows={4} value={avoidKeywords} placeholder="security clearance" onChange={(e) => (setStatus('idle'), setAvoidKeywords(e.target.value))} />
          <span className="hint">Checked in the title and description, before scoring.</span>
        </label>
      </div>
      <div className="row">
        <label>
          Scoring slots for company boards (%)
          <input
            type="number"
            min={0}
            max={100}
            value={prefs.boardShare}
            onChange={(e) => {
              const boardShare = Math.max(0, Math.min(100, Number(e.target.value) || 0))
              patch({ boardShare, alertShare: Math.min(prefs.alertShare, 100 - boardShare) })
            }}
          />
        </label>
        <label>
          Scoring slots for job alerts (%)
          <input
            type="number"
            min={0}
            max={100 - prefs.boardShare}
            value={prefs.alertShare}
            onChange={(e) => patch({ alertShare: Math.max(0, Math.min(100 - prefs.boardShare, Number(e.target.value) || 0)) })}
          />
        </label>
        <span className="hint">
          Each scan scores a fixed number of roles, and this decides where they come from. Boards (Greenhouse, Lever, Ashby,
          Workable, SmartRecruiters) come with the full description; alert roles (LinkedIn, Jobright) and Adzuna carry only a
          title, place and excerpt; web search finds single postings. Boards and alerts get the shares above (50 and 25 is the
          default), and the other {Math.max(0, 100 - prefs.boardShare - prefs.alertShare)}% is split evenly between Adzuna and web
          search. A source with too few roles hands its slots to the others.
        </span>
      </div>
      <label className="inline">
        <input type="checkbox" checked={prefs.levelCheck} onChange={(e) => patch({ levelCheck: e.target.checked })} />
        Check how open each role is to new grads
      </label>
      <span className="hint">
        Most roles that welcome new graduates are titled just "Software Engineer"; the welcome is in the description ("new grads
        encouraged", "0-2 years"). This reads each candidate's description, looks for those phrases and the years it asks for, and
        has a small model judge the unclear ones. Each role is judged once. It only moves roles up or down the queue for scoring (the
        two point values under Ranking points); it never removes a role.
      </span>
      <div className="row">
        <label>
          Roles scored per company, per scan
          <input
            type="number"
            min={1}
            max={10}
            value={prefs.perCompany}
            onChange={(e) => patch({ perCompany: Math.max(1, Math.min(10, Number(e.target.value) || 1)) })}
          />
          <span className="hint">
            1 scores only each company's best role in a scan, so the scan covers as many different companies as it can.
            That company's other matching roles wait and are scored in later scans. Raise it to let one company take more of
            the scoring slots.
          </span>
        </label>
      </div>
      <details>
        <summary>Ranking points</summary>
        <p className="hint">
          Words in the title. The biggest matching bonus counts once; negative numbers push a posting down.
        </p>
        {prefs.weights.titleBoosts.map((boost, i) => (
          <div className="row" key={i}>
            <input
              className="grow"
              placeholder="Title phrase, like junior"
              value={boost.word}
              onChange={(e) => setBoost(i, { word: e.target.value })}
            />
            <input
              type="number"
              min={-100}
              max={100}
              value={boost.points}
              onChange={(e) => setBoost(i, { points: Number(e.target.value) })}
            />
            <button type="button" className="danger" onClick={() => setWeights({ titleBoosts: prefs.weights.titleBoosts.filter((_, j) => j !== i) })}>
              Remove
            </button>
          </div>
        ))}
        <div>
          <button
            type="button"
            disabled={prefs.weights.titleBoosts.length >= 20}
            onClick={() => setWeights({ titleBoosts: [...prefs.weights.titleBoosts, { word: '', points: 10 }] })}
          >
            Add title phrase
          </button>
        </div>
        <div className="row weights">
          {WEIGHT_FIELDS.map(([key, label]) => (
            <label key={key}>
              {label}
              <input type="number" min={0} max={100} value={prefs.weights[key]} onChange={(e) => setWeights({ [key]: Number(e.target.value) })} />
            </label>
          ))}
        </div>
      </details>

      <h2>Outreach</h2>
      <p className="hint">
        After each scan the agent finds recruiters and engineering managers at roles scoring at or above this number
        and drafts a message to each. You review and send them yourself.
      </p>
      <div className="row">
        <label className="inline">
          <input type="checkbox" checked={prefs.outreachAuto} onChange={(e) => patch({ outreachAuto: e.target.checked })} />
          Draft automatically after each scan
        </label>
        <label>
          Minimum fit score
          <input
            type="number"
            min={0}
            max={100}
            value={prefs.outreachMinScore}
            onChange={(e) => patch({ outreachMinScore: Math.max(0, Math.min(100, Number(e.target.value))) })}
          />
        </label>
      </div>
      <label>
        How your messages should sound
        <textarea
          rows={3}
          maxLength={600}
          value={prefs.outreachStyle}
          placeholder="Plain and warm, short sentences, no buzzwords. Lead with a project, not with my degree."
          onChange={(e) => patch({ outreachStyle: e.target.value })}
        />
      </label>
      <label>
        Sign-off
        <textarea
          rows={3}
          maxLength={300}
          value={prefs.signature}
          placeholder={'Best,\nYour name\nlinkedin.com/in/you'}
          onChange={(e) => patch({ signature: e.target.value })}
        />
        <span className="hint">
          Added under every email exactly as written. Include your closing word and your name. Leave it empty and drafts
          end with just "Best,".
        </span>
      </label>

      <h2>Companies to watch</h2>
      <p className="hint">
        The daily scout reads these public job boards. The board token is the last part of the board URL, like{' '}
        <code>boards.greenhouse.io/<b>stripe</b></code>. For Workable it is the name in <code>apply.workable.com/<b>acme</b></code>,
        and for SmartRecruiters the name in <code>jobs.smartrecruiters.com/<b>Acme</b></code> (capital letters matter).
      </p>
      <details open={prefs.watchlist.length <= 15}>
        <summary>{prefs.watchlist.length} companies</summary>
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
      </details>
      <div>
        <button
          type="button"
          onClick={() => patch({ watchlist: [...prefs.watchlist, { name: '', ats: 'greenhouse', boardToken: '' }] })}
          disabled={prefs.watchlist.length >= MAX_WATCHLIST}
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
      {searchFound.length > 0 && (
        <>
          <h2>Found by search ({searchFound.length})</h2>
          <p className="hint">
            Active companies are scanned every time. Watch moves one to your watchlist above. Ignore stops
            scanning it.
          </p>
          <DiscoveredRows items={searchFound} onChange={changeCompany} />
        </>
      )}
      {harvested.length > 0 && (
        <details>
          <summary>
            <strong>Harvested boards</strong> ({harvested.filter((c) => c.status === 'active').length} active of {harvested.length})
          </summary>
          <p className="hint">
            Found by scripts/harvest_boards.py in the Common Crawl index. Each had a role that fits you when it was checked.
            They are scanned every time, like the others.
          </p>
          <DiscoveredRows items={harvested} onChange={changeCompany} />
        </details>
      )}
    </form>
  )
}
