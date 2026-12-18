import { useCallback, useEffect, useState } from 'react'
import { useApi } from '../api'
import { FactForm } from '../components/FactForm'
import { FACT_TYPES } from '../types'
import type { Fact, FactInput } from '../types'

type Editing = { mode: 'new' } | { mode: 'edit'; fact: Fact } | null

function period(fact: Fact): string {
  if (!fact.startDate && !fact.endDate) return ''
  return `${fact.startDate || '?'} – ${fact.endDate || 'present'}`
}

export function FactsPage() {
  const api = useApi()
  const [facts, setFacts] = useState<Fact[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [editing, setEditing] = useState<Editing>(null)
  const [q, setQ] = useState('')
  const [type, setType] = useState('')

  const load = useCallback(async () => {
    try {
      setError(null)
      setFacts(await api.listFacts({ q: q.trim(), type }))
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load facts')
    }
  }, [api, q, type])

  // Small debounce so typing in the search box doesn't fire a request per key.
  useEffect(() => {
    const timer = setTimeout(() => void load(), 250)
    return () => clearTimeout(timer)
  }, [load])

  async function save(input: FactInput) {
    if (editing?.mode === 'edit') await api.updateFact(editing.fact.factId, input)
    else await api.createFact(input)
    setEditing(null)
    await load()
  }

  async function remove(fact: Fact) {
    if (!window.confirm(`Delete "${fact.title}"? This cannot be undone.`)) return
    try {
      await api.deleteFact(fact.factId)
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not delete')
    }
  }

  if (editing) {
    return (
      <FactForm
        initial={editing.mode === 'edit' ? editing.fact : undefined}
        onSave={save}
        onCancel={() => setEditing(null)}
      />
    )
  }

  return (
    <section>
      <div className="row toolbar">
        <input
          className="grow"
          type="search"
          placeholder="Search facts…"
          value={q}
          onChange={(e) => setQ(e.target.value)}
        />
        <select value={type} onChange={(e) => setType(e.target.value)}>
          <option value="">All types</option>
          {FACT_TYPES.map((t) => (
            <option key={t}>{t}</option>
          ))}
        </select>
        <button className="primary" onClick={() => setEditing({ mode: 'new' })}>
          Add fact
        </button>
      </div>

      {error && <p className="error">{error}</p>}
      {facts === null && !error && <p className="muted">Loading…</p>}
      {facts?.length === 0 && (
        <p className="muted empty">
          {q || type
            ? 'No facts match.'
            : 'Nothing here yet. Add the experiences, projects and numbers you want agents to draw on.'}
        </p>
      )}

      <ul className="facts">
        {facts?.map((fact) => (
          <li key={fact.factId} className="card">
            <div className="row">
              <span className={`badge ${fact.type}`}>{fact.type}</span>
              <strong className="grow">{fact.title}</strong>
              <code className="small muted" title="Agents cite facts by this id">
                {fact.factId}
              </code>
            </div>
            {(fact.org || period(fact)) && (
              <div className="small muted">{[fact.org, period(fact)].filter(Boolean).join(' · ')}</div>
            )}
            <p>{fact.text}</p>
            {fact.details && <p className="small muted pre">{fact.details}</p>}
            <div className="row">
              <span className="grow tags">
                {fact.tags.map((t) => (
                  <span key={t} className="tag">
                    {t}
                  </span>
                ))}
              </span>
              <button onClick={() => setEditing({ mode: 'edit', fact })}>Edit</button>
              <button className="danger" onClick={() => void remove(fact)}>
                Delete
              </button>
            </div>
          </li>
        ))}
      </ul>
    </section>
  )
}
