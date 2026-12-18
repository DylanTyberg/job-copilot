import { useCallback, useEffect, useState } from 'react'
import { useApi } from '../api'
import { safeUrl } from '../lib/format'
import { STAGES } from '../types'
import type { Application, ApplicationInput, Stage } from '../types'

const ACTIVE: Stage[] = ['saved', 'applied', 'screen', 'interview', 'offer']
const CLOSED: Stage[] = ['rejected', 'withdrawn']

const EMPTY: ApplicationInput = { company: '', title: '', url: '', stage: 'applied', notes: '' }

function toInput(app: Application): ApplicationInput {
  return { company: app.company, title: app.title, url: app.url, stage: app.stage, notes: app.notes }
}

function AppCard({ app, onSave, onDelete }: {
  app: Application
  onSave: (id: string, input: ApplicationInput) => Promise<void>
  onDelete: (app: Application) => void
}) {
  const [editing, setEditing] = useState(false)
  const [notes, setNotes] = useState(app.notes)
  const link = safeUrl(app.url)
  const last = app.history[app.history.length - 1]

  return (
    <li className="card">
      <div className="row">
        <div className="grow">
          <strong>{app.title}</strong>
          <div className="small muted">
            {app.company}
            {link && (
              <>
                {' · '}
                <a href={link} target="_blank" rel="noopener noreferrer">
                  posting
                </a>
              </>
            )}
            {last && ` · ${last.stage} on ${last.at.slice(0, 10)}${last.source === 'email' ? ' (from email)' : ''}`}
          </div>
        </div>
        <select
          aria-label="Stage"
          value={app.stage}
          onChange={(e) => void onSave(app.appId, { ...toInput(app), stage: e.target.value as Stage })}
        >
          {STAGES.map((s) => (
            <option key={s}>{s}</option>
          ))}
        </select>
      </div>
      {app.notes && !editing && <p className="small pre">{app.notes}</p>}
      {editing && (
        <>
          <textarea rows={3} value={notes} maxLength={4000} onChange={(e) => setNotes(e.target.value)} />
          <div className="row end">
            <button onClick={() => (setNotes(app.notes), setEditing(false))}>Cancel</button>
            <button
              className="primary"
              onClick={() => void onSave(app.appId, { ...toInput(app), notes }).then(() => setEditing(false))}
            >
              Save notes
            </button>
          </div>
        </>
      )}
      {!editing && (
        <div className="row end">
          <button onClick={() => setEditing(true)}>{app.notes ? 'Edit notes' : 'Add notes'}</button>
          <button className="danger" onClick={() => onDelete(app)}>
            Delete
          </button>
        </div>
      )}
    </li>
  )
}

export function PipelinePage() {
  const api = useApi()
  const [apps, setApps] = useState<Application[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)
  const [form, setForm] = useState<ApplicationInput>(EMPTY)

  const load = useCallback(async () => {
    try {
      setApps(await api.listApplications())
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load the pipeline')
    }
  }, [api])

  useEffect(() => {
    void load()
  }, [load])

  async function save(id: string, input: ApplicationInput) {
    setError(null)
    try {
      const updated = await api.updateApplication(id, input)
      setApps((list) => list?.map((a) => (a.appId === id ? updated : a)) ?? null)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save')
    }
  }

  async function remove(app: Application) {
    if (!window.confirm(`Delete ${app.company}: ${app.title}? This cannot be undone.`)) return
    try {
      await api.deleteApplication(app.appId)
      setApps((list) => list?.filter((a) => a.appId !== app.appId) ?? null)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not delete')
    }
  }

  async function add(event: React.FormEvent) {
    event.preventDefault()
    setError(null)
    try {
      await api.createApplication(form)
      setForm(EMPTY)
      setAdding(false)
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not add')
    }
  }

  const group = (stages: Stage[]) =>
    stages
      .map((stage) => ({ stage, items: apps?.filter((a) => a.stage === stage) ?? [] }))
      .filter((g) => g.items.length > 0)

  return (
    <section>
      <div className="row toolbar">
        <h2 className="grow">Pipeline</h2>
        <button className="primary" onClick={() => setAdding((v) => !v)}>
          {adding ? 'Close' : 'Add application'}
        </button>
      </div>

      {adding && (
        <form className="card form" onSubmit={add} style={{ marginBottom: '1rem' }}>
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

      {error && <p className="error">{error}</p>}
      {apps === null && !error && <p className="muted">Loading…</p>}
      {apps?.length === 0 && (
        <p className="muted empty">Nothing in your pipeline yet. Track a role from the Roles tab, or add one here.</p>
      )}

      {[...group(ACTIVE), ...group(CLOSED)].map(({ stage, items }) => (
        <div key={stage}>
          <h3 className="stage">
            {stage} <span className="muted small">{items.length}</span>
          </h3>
          <ul className="facts">
            {items.map((app) => (
              <AppCard key={app.appId} app={app} onSave={save} onDelete={(a) => void remove(a)} />
            ))}
          </ul>
        </div>
      ))}
    </section>
  )
}
