import { useState } from 'react'
import { FACT_TYPES } from '../types'
import type { Fact, FactInput, FactType } from '../types'

const EMPTY: FactInput = {
  type: 'experience',
  title: '',
  text: '',
  details: '',
  org: '',
  startDate: '',
  endDate: '',
  tags: [],
}

const DATE_PATTERN = /^(\d{4}(-(0[1-9]|1[0-2]))?)?$/

function parseTags(raw: string): string[] {
  return raw
    .split(',')
    .map((t) => t.trim().toLowerCase())
    .filter(Boolean)
}

interface Props {
  initial?: Fact
  onSave: (fact: FactInput) => Promise<void>
  onCancel: () => void
}

export function FactForm({ initial, onSave, onCancel }: Props) {
  const [form, setForm] = useState<FactInput>(initial ? { ...EMPTY, ...initial } : EMPTY)
  const [tags, setTags] = useState((initial?.tags ?? []).join(', '))
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  const set = <K extends keyof FactInput>(key: K, value: FactInput[K]) => setForm((f) => ({ ...f, [key]: value }))

  async function submit(event: React.FormEvent) {
    event.preventDefault()
    setError(null)
    if (!DATE_PATTERN.test(form.startDate) || !DATE_PATTERN.test(form.endDate)) {
      setError('Dates look like 2024 or 2024-06.')
      return
    }
    setSaving(true)
    try {
      await onSave({
        type: form.type,
        title: form.title,
        text: form.text,
        details: form.details,
        org: form.org,
        startDate: form.startDate,
        endDate: form.endDate,
        tags: parseTags(tags),
      })
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save')
      setSaving(false)
    }
  }

  return (
    <form className="card form" onSubmit={submit}>
      <h2>{initial ? 'Edit fact' : 'New fact'}</h2>
      <div className="row">
        <label>
          Type
          <select value={form.type} onChange={(e) => set('type', e.target.value as FactType)}>
            {FACT_TYPES.map((t) => (
              <option key={t}>{t}</option>
            ))}
          </select>
        </label>
        <label className="grow">
          Title
          <input value={form.title} maxLength={120} required onChange={(e) => set('title', e.target.value)} />
        </label>
        <label>
          Organization
          <input value={form.org} maxLength={120} onChange={(e) => set('org', e.target.value)} />
        </label>
      </div>
      <label>
        The fact, in one or two sentences
        <textarea
          rows={3}
          value={form.text}
          maxLength={1000}
          required
          placeholder="Cut p95 API latency from 900 ms to 220 ms by moving session state to DynamoDB."
          onChange={(e) => set('text', e.target.value)}
        />
        <span className="hint">Agents may only claim what is written here, so include real numbers.</span>
      </label>
      <label>
        Details (optional)
        <textarea rows={3} value={form.details} maxLength={4000} onChange={(e) => set('details', e.target.value)} />
      </label>
      <div className="row">
        <label>
          Start
          <input value={form.startDate} placeholder="2022-03" onChange={(e) => set('startDate', e.target.value)} />
        </label>
        <label>
          End
          <input value={form.endDate} placeholder="2024 or blank" onChange={(e) => set('endDate', e.target.value)} />
        </label>
        <label className="grow">
          Tags (comma separated)
          <input value={tags} placeholder="aws, leadership, python" onChange={(e) => setTags(e.target.value)} />
        </label>
      </div>
      {error && <p className="error">{error}</p>}
      <div className="row end">
        <button type="button" onClick={onCancel}>
          Cancel
        </button>
        <button className="primary" disabled={saving}>
          {saving ? 'Saving…' : 'Save'}
        </button>
      </div>
    </form>
  )
}
