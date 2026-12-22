import { useCallback, useEffect, useMemo, useState } from 'react'
import { useApi } from '../api'
import { BriefBody } from '../components/BriefBody'
import { OutreachPanel } from '../components/OutreachPanel'
import { ScanBar } from '../components/ScanBar'
import { TryBox } from '../components/TryBox'
import { hasContent, safeUrl, timeAgo } from '../lib/format'
import {
  buildOpportunities, compareOpportunities, companySlug, isActive,
  type Opportunity, type SortBy, type StageKey,
} from '../lib/opportunities'
import { DISMISS_REASONS, STAGES } from '../types'
import type {
  Application, ApplicationInput, Brief, DismissReason, Fact, MailCategory, MailItem, Outreach, OutreachHandled,
  Posting, Stage,
} from '../types'

type DetailTab = 'fit' | 'people' | 'brief' | 'timeline'
type Filter = 'active' | StageKey

const TABS: { id: DetailTab; label: string }[] = [
  { id: 'fit', label: 'Fit' },
  { id: 'people', label: 'People and drafts' },
  { id: 'brief', label: 'Company brief' },
  { id: 'timeline', label: 'Timeline' },
]

const FILTERS: { id: Filter; label: string }[] = [
  { id: 'found', label: 'Found' },
  { id: 'saved', label: 'Saved' },
  { id: 'applied', label: 'Applied' },
  { id: 'screen', label: 'Screen' },
  { id: 'interview', label: 'Interview' },
  { id: 'offer', label: 'Offer' },
  { id: 'rejected', label: 'Closed' },
  { id: 'dismissed', label: 'Dismissed' },
  { id: 'active', label: 'All' },
]

const MAIL_LABELS: Record<MailCategory, string> = {
  application_received: 'Application received',
  interview_invite: 'Interview invite',
  assessment: 'Assessment',
  rejection: 'Rejection',
  offer: 'Offer',
  recruiter_outreach: 'Recruiter outreach',
  status_update: 'Update',
  other_job_related: 'Job related',
  not_job_related: 'Other',
}

const EMPTY: ApplicationInput = { company: '', title: '', url: '', stage: 'applied', notes: '' }

const tier = (score: number) => (score >= 80 ? 'strong' : score >= 60 ? 'ok' : 'low')
const toInput = (a: Application): ApplicationInput => ({ company: a.company, title: a.title, url: a.url, stage: a.stage, notes: a.notes })

// ------------------------------------------------------------------ the page

export function JobsPage() {
  const api = useApi()
  const [postings, setPostings] = useState<Posting[]>([])
  const [dismissed, setDismissed] = useState<Posting[] | null>(null)
  const [apps, setApps] = useState<Application[]>([])
  const [briefs, setBriefs] = useState<Brief[]>([])
  const [outreach, setOutreach] = useState<Outreach[]>([])
  const [mail, setMail] = useState<MailItem[]>([])
  const [facts, setFacts] = useState<Map<string, string>>(new Map())
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [filter, setFilter] = useState<Filter>('found')
  const [selected, setSelected] = useState<string | undefined>()
  const [tab, setTab] = useState<DetailTab>('fit')
  const [minScore, setMinScore] = useState(0)
  const [sortBy, setSortBy] = useState<SortBy>('score')
  const [adding, setAdding] = useState(false)
  const [form, setForm] = useState<ApplicationInput>(EMPTY)
  const [showMail, setShowMail] = useState(false)

  const fail = (e: unknown, fallback: string) => setError(e instanceof Error ? e.message : fallback)

  const loadMain = useCallback(async () => {
    try {
      const [fresh, tracked, applications] = await Promise.all([
        api.listPostings('new'), api.listPostings('tracked'), api.listApplications(),
      ])
      setPostings([...fresh, ...tracked])
      setApps(applications)
      setLoaded(true)
    } catch (e) {
      fail(e, 'Could not load your jobs')
    }
  }, [api])
  const loadSide = useCallback(async () => {
    await Promise.all([
      api.listBriefs().then(setBriefs).catch(() => undefined),
      api.listOutreach().then(setOutreach).catch(() => undefined),
      api.listInbox('all').then(setMail).catch(() => undefined),
    ])
  }, [api])

  useEffect(() => {
    void loadMain()
    void loadSide()
    api.listFacts().then((list: Fact[]) => setFacts(new Map(list.map((f) => [f.factId, f.title])))).catch(() => undefined)
  }, [api, loadMain, loadSide])

  useEffect(() => {
    if (filter === 'dismissed' && dismissed === null) api.listPostings('dismissed').then(setDismissed).catch((e) => fail(e, 'Could not load'))
  }, [api, filter, dismissed])

  // Check again every few seconds while a brief or a set of drafts is being written.
  const busy = briefs.some((b) => b.status === 'running') || outreach.some((o) => o.status === 'running')
  useEffect(() => {
    if (!busy) return
    const timer = window.setInterval(() => void loadSide(), 4000)
    return () => window.clearInterval(timer)
  }, [busy, loadSide])

  const all = useMemo(() => buildOpportunities([...postings, ...(dismissed ?? [])], apps), [postings, dismissed, apps])
  const outreachByPosting = useMemo(() => new Map(outreach.map((o) => [o.postingKey, o])), [outreach])
  const briefBySlug = useMemo(() => new Map(briefs.map((b) => [b.briefId, b])), [briefs])
  const review = mail.filter((m) => m.status === 'review')

  const counts = useMemo(() => {
    const c = new Map<Filter, number>()
    for (const o of all) {
      c.set(o.stage, (c.get(o.stage) ?? 0) + 1)
      if (isActive(o)) c.set('active', (c.get('active') ?? 0) + 1)
    }
    c.set('rejected', (c.get('rejected') ?? 0) + (c.get('withdrawn') ?? 0))
    return c
  }, [all])

  const shown = useMemo(() => {
    const keep = (o: Opportunity) => {
      if (filter === 'active') return isActive(o)
      if (filter === 'rejected') return o.stage === 'rejected' || o.stage === 'withdrawn'
      return o.stage === filter
    }
    return all
      .filter(keep)
      .filter((o) => !o.posting || o.stage !== 'found' || o.posting.score >= minScore)
      .sort(compareOpportunities(sortBy))
  }, [all, filter, minScore, sortBy])

  const current = all.find((o) => o.key === selected) ?? shown[0]
  const hidden = filter === 'active' || filter === 'found' ? all.filter((o) => o.stage === 'found' && o.posting && o.posting.score < minScore).length : 0

  // ---- actions

  async function act(work: () => Promise<unknown>, done?: string) {
    setError(null)
    setNotice(null)
    try {
      await work()
      if (done) setNotice(done)
    } catch (e) {
      fail(e, 'That did not work')
    }
  }

  const track = (p: Posting) => act(async () => {
    await api.trackPosting(p.postingKey)
    await loadMain()
    setTab('timeline')
  })
  const dismiss = (p: Posting, reason: DismissReason) => act(async () => {
    await api.dismissPosting(p.postingKey, reason)
    setPostings((l) => l.filter((x) => x.postingKey !== p.postingKey))
    setDismissed(null)
  })
  const restore = (p: Posting) => act(async () => {
    await api.restorePosting(p.postingKey)
    setDismissed((l) => l?.filter((x) => x.postingKey !== p.postingKey) ?? null)
    await loadMain()
  })
  const company = (p: Posting, action: 'watch' | 'ignore') => act(async () => {
    if (action === 'watch') await api.watchCompany(p.companyKey)
    else await api.ignoreCompany(p.companyKey)
    await loadMain()
  }, action === 'watch' ? `${p.company} is on your watchlist and will be scanned every time.` : `Ignoring ${p.company}. Its new roles were dismissed.`)

  const deletePosting = (p: Posting, app?: Application) => {
    const extra = app ? ' Its application and timeline are deleted too.' : ''
    if (!window.confirm(`Delete ${p.company}: ${p.title}?${extra} This cannot be undone, and a later scan may find the role again. Dismiss it instead to keep it hidden.`)) return
    void act(async () => {
      await api.deletePosting(p.postingKey)
      setPostings((l) => l.filter((x) => x.postingKey !== p.postingKey))
      setDismissed((l) => l?.filter((x) => x.postingKey !== p.postingKey) ?? null)
      if (app) setApps((l) => l.filter((a) => a.appId !== app.appId))
      setOutreach((l) => l.filter((x) => x.postingKey !== p.postingKey))
      setSelected(undefined)
      await loadMain()
    }, 'Role deleted.')
  }
  const saveApp = (id: string, input: ApplicationInput) => act(async () => {
    const updated = await api.updateApplication(id, input)
    setApps((l) => l.map((a) => (a.appId === id ? updated : a)))
    void loadSide() // a stage change can start a brief
  })
  const deleteApp = (a: Application) => {
    if (!window.confirm(`Delete ${a.company}: ${a.title}? This cannot be undone.`)) return
    void act(async () => {
      await api.deleteApplication(a.appId)
      await loadMain()
    })
  }
  async function addApp(event: React.FormEvent) {
    event.preventDefault()
    await act(async () => {
      const created = await api.createApplication(form)
      setForm(EMPTY)
      setAdding(false)
      await loadMain()
      setFilter('active')
      setSelected(`app:${created.appId}`)
      setTab('timeline')
    })
  }

  const startOutreach = (postingKey: string) => act(async () => {
    const started = await api.startOutreach(postingKey)
    setOutreach((l) => [started, ...l.filter((o) => o.outreachId !== started.outreachId)])
  })
  const markOutreach = (o: Outreach, handled: OutreachHandled) => act(async () => {
    const updated = await api.updateOutreach(o.outreachId, handled)
    setOutreach((l) => l.map((x) => (x.outreachId === updated.outreachId ? updated : x)))
  })
  const sweep = () => act(async () => {
    await api.sweepOutreach()
    window.setTimeout(() => void loadSide(), 6000)
  }, 'Writing drafts for your high-scoring roles. They show up on each role as they finish.')

  const startBrief = (o: Opportunity) => act(async () => {
    const started = await api.startBrief({ company: o.company, role: o.title, appId: o.app?.appId })
    setBriefs((l) => [started, ...l.filter((b) => b.briefId !== started.briefId)])
  })
  const deleteBrief = (b: Brief) => {
    if (!window.confirm(`Delete the brief for ${b.company}?`)) return
    void act(async () => {
      await api.deleteBrief(b.briefId)
      setBriefs((l) => l.filter((x) => x.briefId !== b.briefId))
    })
  }
  const answerMail = (m: MailItem, action: 'accept' | 'dismiss') => act(async () => {
    await (action === 'accept' ? api.acceptMail(m.mailId) : api.dismissMail(m.mailId))
    await Promise.all([loadMain(), loadSide()])
  })

  return (
    <section>
      <ScanBar onFinished={() => { void loadMain(); window.setTimeout(() => void loadSide(), 8000) }} />
      <TryBox />

      <div className="row toolbar" style={{ marginTop: '0.8rem' }}>
        <div className="grow chips">
          {FILTERS.filter((f) => ['active', 'found', 'dismissed'].includes(f.id) || (counts.get(f.id) ?? 0) > 0).map((f) => (
            <button key={f.id} className={filter === f.id ? 'tab active' : 'tab'} onClick={() => setFilter(f.id)}>
              {f.label}
              {f.id !== 'dismissed' || dismissed ? ` ${counts.get(f.id) ?? 0}` : ''}
            </button>
          ))}
        </div>
        {review.length > 0 && (
          <button onClick={() => setShowMail((v) => !v)}>
            {review.length} email{review.length === 1 ? '' : 's'} to review
          </button>
        )}
        <button onClick={() => void sweep()} title="Find contacts and draft messages for every role at or above your outreach score">
          Draft outreach
        </button>
        <button className="primary" onClick={() => setAdding((v) => !v)}>
          {adding ? 'Close' : 'Add application'}
        </button>
      </div>

      {adding && (
        <form className="card form" onSubmit={(e) => void addApp(e)} style={{ marginBottom: '1rem' }}>
          <div className="row">
            <label className="grow">
              Company
              <input required maxLength={120} value={form.company} onChange={(e) => setForm({ ...form, company: e.target.value })} />
            </label>
            <label className="grow">
              Role
              <input required maxLength={160} value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} />
            </label>
            <label>
              Stage
              <select value={form.stage} onChange={(e) => setForm({ ...form, stage: e.target.value as Stage })}>
                {STAGES.map((s) => (
                  <option key={s}>{s}</option>
                ))}
              </select>
            </label>
          </div>
          <label>
            Posting link (optional)
            <input type="url" value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} />
          </label>
          <div className="row end">
            <button className="primary">Add</button>
          </div>
        </form>
      )}

      {showMail && review.length > 0 && (
        <div className="card mailreview">
          <p className="hint">Forwarded emails the app was not sure about. Clear ones already moved your applications.</p>
          <ul className="plain">
            {review.map((m) => (
              <li key={m.mailId} className="row">
                <span className="grow">
                  <strong>{m.company || m.sender || 'Unknown sender'}</strong>
                  {m.jobTitle && <span className="small muted"> · {m.jobTitle}</span>}
                  <span className="badge" style={{ marginLeft: '0.5rem' }}>{MAIL_LABELS[m.category]}</span>
                  <div className="small muted">{m.subject} · {timeAgo(m.receivedAt)}</div>
                  {m.summary && <div className="small">{m.summary}</div>}
                </span>
                <button className="primary" onClick={() => void answerMail(m, 'accept')}>
                  {m.appId ? (m.stage ? `Move to ${m.stage}` : 'Mark handled') : 'Add to pipeline'}
                </button>
                <button onClick={() => void answerMail(m, 'dismiss')}>Dismiss</button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {error && <p className="error">{error}</p>}
      {notice && <p className="muted">{notice}</p>}

      <div className="jobs">
        <div className="joblist">
          <div className="row" style={{ marginBottom: '0.4rem' }}>
            <label className="inline" title="Priority adds your ranking points (junior title, matching skills, freshness) to the fit score">
              Sort
              <select value={sortBy} onChange={(e) => setSortBy(e.target.value as SortBy)}>
                <option value="score">Fit score</option>
                <option value="priority">Priority</option>
              </select>
            </label>
            <label className="inline">
              Found roles
              <select value={minScore} onChange={(e) => setMinScore(Number(e.target.value))}>
                <option value={70}>70 and up</option>
                <option value={50}>50 and up</option>
                <option value={0}>All</option>
              </select>
            </label>
          </div>
          {!loaded && !error && <p className="muted">Loading…</p>}
          {loaded && shown.length === 0 && (
            <p className="muted empty">
              {filter === 'found'
                ? 'No new roles waiting. Press Scan now, or open Saved, Applied or All to see the rest.'
                : filter === 'active'
                  ? 'Nothing here yet. Add companies under Preferences and press Scan now, or add an application.'
                  : 'Nothing in this stage.'}
            </p>
          )}
          {hidden > 0 && <p className="muted small">{hidden} lower-scoring found roles hidden.</p>}
          <ul className="plain">
            {shown.map((o) => (
              <JobRow
                key={o.key}
                o={o}
                active={current?.key === o.key}
                outreach={o.posting ? outreachByPosting.get(o.posting.postingKey) : undefined}
                brief={briefBySlug.get(companySlug(o.company))}
                onSelect={() => setSelected(o.key)}
              />
            ))}
          </ul>
        </div>

        <div className="jobdetail card">
          {!current ? (
            <p className="muted">Select a role to see its details.</p>
          ) : (
            <Detail
              o={current}
              tab={tab}
              onTab={setTab}
              outreach={current.posting ? outreachByPosting.get(current.posting.postingKey) : undefined}
              brief={briefBySlug.get(companySlug(current.company))}
              mail={mail.filter((m) => current.app && m.appId === current.app.appId)}
              facts={facts}
              actions={{ track, dismiss, restore, company, saveApp, deleteApp, deletePosting, startOutreach, markOutreach, startBrief, deleteBrief }}
            />
          )}
        </div>
      </div>
    </section>
  )
}

// ------------------------------------------------------------------ the list

function JobRow({ o, active, outreach, brief, onSelect }: {
  o: Opportunity
  active: boolean
  outreach?: Outreach
  brief?: Brief
  onSelect: () => void
}) {
  const score = o.posting?.score
  return (
    <li>
      <button className={active ? 'jobrow active' : 'jobrow'} onClick={onSelect}>
        <span className={score === undefined ? 'score' : `score ${tier(score)}`}>{score ?? '–'}</span>
        <span className="grow">
          <strong>{o.title}</strong>
          <span className="small muted block">
            {[o.company, o.posting?.location].filter(Boolean).join(' · ')}
          </span>
        </span>
        <span className="chiprow">
          {o.stage !== 'found' && <span className={`badge stage-${o.stage}`}>{o.stage}</span>}
          {outreach?.status === 'running' && <span className="badge">drafting…</span>}
          {outreach?.status === 'ready' && outreach.handled === 'new' && <span className="badge good">drafts</span>}
          {outreach?.status === 'ready' && outreach.handled === 'contacted' && <span className="badge">contacted</span>}
          {brief && (brief.status === 'running' || hasContent(brief)) && (
            <span className="badge">{brief.status === 'running' ? 'researching…' : 'brief'}</span>
          )}
        </span>
      </button>
    </li>
  )
}

// ---------------------------------------------------------------- the detail

interface Actions {
  track: (p: Posting) => Promise<void>
  dismiss: (p: Posting, reason: DismissReason) => Promise<void>
  restore: (p: Posting) => Promise<void>
  company: (p: Posting, action: 'watch' | 'ignore') => Promise<void>
  saveApp: (id: string, input: ApplicationInput) => Promise<void>
  deleteApp: (a: Application) => void
  deletePosting: (p: Posting, app?: Application) => void
  startOutreach: (postingKey: string) => Promise<void>
  markOutreach: (o: Outreach, handled: OutreachHandled) => Promise<void>
  startBrief: (o: Opportunity) => Promise<void>
  deleteBrief: (b: Brief) => void
}

function Detail({ o, tab, onTab, outreach, brief, mail, facts, actions }: {
  o: Opportunity
  tab: DetailTab
  onTab: (t: DetailTab) => void
  outreach?: Outreach
  brief?: Brief
  mail: MailItem[]
  facts: Map<string, string>
  actions: Actions
}) {
  const p = o.posting
  const link = safeUrl(p?.url ?? o.app?.url ?? '')
  // An application you added by hand has no fit score and no drafts, so those tabs are left out for it.
  const tabs = p ? TABS : TABS.filter((t) => t.id === 'brief' || t.id === 'timeline')
  const active = tabs.some((t) => t.id === tab) ? tab : tabs[0].id
  return (
    <div>
      <div className="row top">
        {p && <span className={`score ${tier(p.score)}`} title="Fit score out of 100">{p.score}</span>}
        <div className="grow">
          <h2 style={{ margin: 0 }}>{o.title}</h2>
          <div className="small muted">
            {[o.company, p?.location, p?.workplace, p?.salary, p?.postedAt ? `posted ${timeAgo(p.postedAt)}` : ''].filter(Boolean).join(' · ')}
            {link && (
              <>
                {' · '}
                <a href={link} target="_blank" rel="noopener noreferrer">open posting</a>
              </>
            )}
          </div>
        </div>
        {p && o.stage === 'found' && (
          <>
            <select
              aria-label="Dismiss with a reason"
              value=""
              onChange={(e) => e.target.value && void actions.dismiss(p, e.target.value as DismissReason)}
            >
              <option value="">Dismiss…</option>
              {DISMISS_REASONS.map((r) => (
                <option key={r.value} value={r.value}>{r.label}</option>
              ))}
            </select>
            <button className="primary" onClick={() => void actions.track(p)}>Track</button>
          </>
        )}
        {p && o.stage === 'dismissed' && (
          <>
            {p.dismissReason && <span className="small muted">{DISMISS_REASONS.find((r) => r.value === p.dismissReason)?.label ?? p.dismissReason}</span>}
            <button onClick={() => void actions.restore(p)}>Restore</button>
          </>
        )}
        {o.app && (
          <select aria-label="Stage" value={o.app.stage} onChange={(e) => void actions.saveApp(o.app!.appId, { ...toInput(o.app!), stage: e.target.value as Stage })}>
            {STAGES.map((s) => (
              <option key={s}>{s}</option>
            ))}
          </select>
        )}
        {p && (
          <button className="danger" title="Delete this role for good" onClick={() => actions.deletePosting(p, o.app)}>
            Delete
          </button>
        )}
      </div>

      <nav className="detailtabs">
        {tabs.map((t) => (
          <button key={t.id} className={active === t.id ? 'tab active' : 'tab'} onClick={() => onTab(t.id)}>
            {t.label}
            {t.id === 'people' && outreach?.status === 'ready' && outreach.handled === 'new' && <span className="dot" />}
          </button>
        ))}
      </nav>

      {active === 'fit' && <FitTab o={o} facts={facts} actions={actions} />}
      {active === 'people' && <PeopleTab o={o} outreach={outreach} facts={facts} actions={actions} />}
      {active === 'brief' && <BriefTab o={o} brief={brief} actions={actions} />}
      {active === 'timeline' && <TimelineTab o={o} mail={mail} actions={actions} />}
    </div>
  )
}

function FitTab({ o, facts, actions }: { o: Opportunity; facts: Map<string, string>; actions: Actions }) {
  const p = o.posting
  if (!p) return null
  return (
    <div>
      {p.source === 'alert' && (
        <p className="small muted">
          Found through a job-alert email, so this was scored from the title, company and place only. Open the posting to read the full description.
        </p>
      )}
      {p.source === 'adzuna' && (
        <p className="small muted">
          Found through Adzuna, so this was scored from the title, company, place and a short excerpt only. Open the posting to read the full description.
        </p>
      )}
      {p.summary && <p>{p.summary}</p>}
      {p.signals.length > 0 && (
        <p className="small muted" title="Free ranking points. They decide which roles the model scores first.">
          Ranked up: {p.signals.join(' · ')}
        </p>
      )}
      {p.reasons.length > 0 && (
        <>
          <h4>Why it fits</h4>
          <ul className="reasons">
            {p.reasons.map((r, i) => (
              <li key={i}>
                {r.text}{' '}
                {r.factIds.map((id) => (
                  <span key={id} className="tag" title={id}>{facts.get(id) ?? id}</span>
                ))}
              </li>
            ))}
          </ul>
        </>
      )}
      {p.concerns.length > 0 && (
        <>
          <h4>Concerns</h4>
          <ul className="concerns small muted">
            {p.concerns.map((c, i) => (
              <li key={i}>{c}</li>
            ))}
          </ul>
        </>
      )}
      {p.status === 'new' && p.source === 'discovered' && (
        <div className="row end">
          <button onClick={() => void actions.company(p, 'ignore')} title="Stop scanning this company">Ignore company</button>
          <button onClick={() => void actions.company(p, 'watch')} title="Add this company to your watchlist">Watch company</button>
        </div>
      )}
    </div>
  )
}

function PeopleTab({ o, outreach, facts, actions }: { o: Opportunity; outreach?: Outreach; facts: Map<string, string>; actions: Actions }) {
  const p = o.posting
  if (!p) return null
  if (!outreach) {
    return (
      <div>
        <p className="muted">
          No drafts yet. Roles at or above your outreach score get contacts and drafts after each scan, or you can
          draft one now. Nothing is ever sent for you.
        </p>
        <button className="primary" onClick={() => void actions.startOutreach(p.postingKey)}>Draft outreach</button>
      </div>
    )
  }
  return (
    <OutreachPanel
      item={outreach}
      facts={facts}
      onHandled={(i, h) => void actions.markOutreach(i, h)}
      onRedo={(i) => void actions.startOutreach(i.postingKey)}
    />
  )
}

function BriefTab({ o, brief, actions }: { o: Opportunity; brief?: Brief; actions: Actions }) {
  if (!brief) {
    return (
      <div>
        <p className="muted">
          No brief for {o.company} yet. An agent searches the web and writes what to know and prepare. It also starts
          on its own when an application reaches screen or interview.
        </p>
        <button className="primary" onClick={() => void actions.startBrief(o)}>Research {o.company}</button>
      </div>
    )
  }
  const running = brief.status === 'running'
  return (
    <div>
      <div className="row">
        <span className="badge">{running ? 'researching…' : brief.status}</span>
        {brief.trigger === 'stage' && <span className="badge">auto</span>}
        <span className="small muted grow">{brief.finishedAt ? timeAgo(brief.finishedAt) : ''}</span>
        <button disabled={running} onClick={() => void actions.startBrief(o)}>Refresh</button>
        <button className="danger" onClick={() => actions.deleteBrief(brief)}>Delete</button>
      </div>
      {brief.status === 'failed' && <p className="error small">{brief.error}</p>}
      <BriefBody brief={brief} />
    </div>
  )
}

function TimelineTab({ o, mail, actions }: { o: Opportunity; mail: MailItem[]; actions: Actions }) {
  const app = o.app
  const [editing, setEditing] = useState(false)
  const [notes, setNotes] = useState(app?.notes ?? '')
  if (!app) {
    return (
      <div>
        <p className="muted">Track this role to follow it through your pipeline, with notes and any emails about it.</p>
        {o.posting && o.stage === 'found' && (
          <button className="primary" onClick={() => void actions.track(o.posting!)}>Track</button>
        )}
      </div>
    )
  }
  const events = [...app.history].reverse()
  return (
    <div>
      <h4>Stages</h4>
      <ul className="points">
        {events.map((e, i) => (
          <li key={i}>
            <strong>{e.stage}</strong> <span className="muted small">{e.at.slice(0, 10)}{e.source === 'email' ? ' · from email' : e.source === 'scout' ? ' · from the scout' : ''}</span>
          </li>
        ))}
      </ul>
      {mail.length > 0 && (
        <>
          <h4>Emails</h4>
          <ul className="points">
            {mail.map((m) => (
              <li key={m.mailId}>
                <span className="badge">{MAIL_LABELS[m.category]}</span> {m.subject}
                <div className="small muted">{timeAgo(m.receivedAt)}{m.stage ? ` · suggested ${m.stage}` : ''}{m.deadline ? ` · deadline ${m.deadline}` : ''}</div>
                {m.summary && <div className="small">{m.summary}</div>}
              </li>
            ))}
          </ul>
        </>
      )}
      <h4>Notes</h4>
      {!editing ? (
        <>
          {app.notes ? <p className="small pre">{app.notes}</p> : <p className="muted small">No notes.</p>}
          <div className="row end">
            <button onClick={() => (setNotes(app.notes), setEditing(true))}>{app.notes ? 'Edit notes' : 'Add notes'}</button>
            <button className="danger" onClick={() => actions.deleteApp(app)}>Delete application</button>
          </div>
        </>
      ) : (
        <>
          <textarea rows={4} value={notes} maxLength={4000} onChange={(e) => setNotes(e.target.value)} />
          <div className="row end">
            <button onClick={() => setEditing(false)}>Cancel</button>
            <button className="primary" onClick={() => void actions.saveApp(app.appId, { ...toInput(app), notes }).then(() => setEditing(false))}>
              Save notes
            </button>
          </div>
        </>
      )}
    </div>
  )
}
