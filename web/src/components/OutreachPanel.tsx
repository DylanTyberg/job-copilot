import { useState } from 'react'
import { safeUrl, timeAgo } from '../lib/format'
import type { Contact, Outreach, OutreachDraft, OutreachHandled } from '../types'

const EMAIL = /^[^\s@<>"']+@[^\s@<>"']+\.[A-Za-z]{2,}$/

function copy(text: string): Promise<void> {
  return navigator.clipboard.writeText(text)
}

function mailto(email: string, subject: string, body: string): string | undefined {
  if (!EMAIL.test(email)) return undefined
  return `mailto:${email}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`
}

function ContactLine({ c }: { c: Contact }) {
  const profile = safeUrl(c.profileUrl)
  return (
    <li>
      <strong>{c.name}</strong> <span className="muted">{c.title}</span>{' '}
      <span className="badge">{c.source === 'hunter' ? 'Hunter' : 'web search'}</span>
      {c.email && (
        <>
          {' '}
          <code>{c.email}</code>{' '}
          <span className="small muted">{c.emailVerified ? 'verified' : `${c.emailConfidence}% likely`}</span>
        </>
      )}
      {profile && (
        <>
          {' · '}
          <a href={profile} target="_blank" rel="noopener noreferrer">
            profile
          </a>
        </>
      )}
    </li>
  )
}

function Draft({ draft, facts }: { draft: OutreachDraft; facts: Map<string, string> }) {
  const [subject, setSubject] = useState(draft.subject)
  const [body, setBody] = useState(draft.body)
  const [note, setNote] = useState(draft.linkedinNote)
  const [copied, setCopied] = useState('')
  const link = mailto(draft.email, subject, body)
  const profile = safeUrl(draft.profileUrl)

  async function doCopy(what: string, text: string) {
    try {
      await copy(text)
      setCopied(what)
      window.setTimeout(() => setCopied(''), 1500)
    } catch {
      setCopied('Copy failed: select the text and copy it by hand')
    }
  }

  return (
    <div className="draft">
      <h4>
        {draft.contactName ? `To ${draft.contactName}` : 'General message'}
        {draft.contactTitle && <span className="muted small"> · {draft.contactTitle}</span>}
      </h4>
      <label>
        Subject
        <input value={subject} onChange={(e) => setSubject(e.target.value)} maxLength={120} />
      </label>
      <label>
        Email
        <textarea className="draftbody" rows={11} value={body} onChange={(e) => setBody(e.target.value)} />
      </label>
      {draft.factIds.length > 0 && (
        <p className="small muted">
          Based on: {draft.factIds.map((id) => facts.get(id) ?? id).join(' · ')}
          {draft.angle && ` · ${draft.angle}`}
        </p>
      )}
      <div className="row">
        <button className="primary" onClick={() => void doCopy('Email copied', `Subject: ${subject}\n\n${body}`)}>
          Copy email
        </button>
        {link && (
          <a className="button" href={link}>
            Open in your mail app
          </a>
        )}
        {profile && (
          <a className="button" href={profile} target="_blank" rel="noopener noreferrer">
            Open profile
          </a>
        )}
        {copied && <span className="small muted">{copied}</span>}
      </div>
      {draft.linkedinNote && (
        <>
          <label>
            LinkedIn note ({note.length}/300)
            <textarea rows={3} value={note} maxLength={300} onChange={(e) => setNote(e.target.value)} />
          </label>
          <div className="row">
            <button onClick={() => void doCopy('Note copied', note)}>Copy note</button>
          </div>
        </>
      )}
      <p className="hint">Edits here are not saved. Nothing is sent until you send it yourself.</p>
    </div>
  )
}


/** Contacts and drafts for one role, with what you can do with them. */
export function OutreachPanel({ item, facts, onHandled, onRedo }: {
  item: Outreach
  facts: Map<string, string>
  onHandled: (item: Outreach, handled: OutreachHandled) => void
  onRedo: (item: Outreach) => void
}) {
  const running = item.status === 'running'
  const source = item.contactSource === 'hunter' ? 'Hunter' : item.contactSource === 'web' ? 'web search' : 'no contact found'
  return (
    <div>
      <div className="row">
        <span className="badge">{running ? 'drafting…' : item.status === 'failed' ? 'failed' : source}</span>
        {item.handled !== 'new' && <span className="badge">{item.handled}</span>}
        <span className="small muted grow">{item.finishedAt ? timeAgo(item.finishedAt) : ''}</span>
      </div>
      {item.status === 'failed' && <p className="error small">{item.error}</p>}
      {item.drafts.length > 0 && (
        <>
          {item.contacts.length > 0 ? (
            <>
              <h4>People found</h4>
              <ul className="points">
                {item.contacts.map((c, i) => (
                  <ContactLine key={i} c={c} />
                ))}
              </ul>
            </>
          ) : (
            <p className="muted small">
              No contact was found for this company, so this is a general message. Look up the recruiter or hiring
              manager on LinkedIn and address it to them.
            </p>
          )}
          {item.drafts.map((d, i) => (
            <Draft key={`${item.finishedAt}-${i}`} draft={d} facts={facts} />
          ))}
          {item.warnings.length > 0 && (
            <ul className="points muted small">
              {item.warnings.map((w, i) => (
                <li key={i}>{w}</li>
              ))}
            </ul>
          )}
        </>
      )}
      <div className="row end">
        <button disabled={running} onClick={() => onRedo(item)} title="Write new drafts for this role">
          Redraft
        </button>
        {item.handled !== 'new' && <button onClick={() => onHandled(item, 'new')}>Move back</button>}
        {item.handled === 'new' && item.drafts.length > 0 && (
          <>
            <button onClick={() => onHandled(item, 'skipped')}>Skip</button>
            <button className="primary" onClick={() => onHandled(item, 'contacted')} disabled={running}>
              Mark contacted
            </button>
          </>
        )}
      </div>
    </div>
  )
}
