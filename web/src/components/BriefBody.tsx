import { hasContent, safeUrl } from '../lib/format'
import type { Brief, SourcedPoint } from '../types'

/** Links like [1] [3] to the sources a statement came from. */
function Cites({ numbers, urls }: { numbers: number[]; urls: Map<number, string> }) {
  return (
    <>
      {numbers.map((n) => {
        const href = safeUrl(urls.get(n) ?? '')
        return href ? (
          <a key={n} className="cite" href={href} target="_blank" rel="noopener noreferrer">
            [{n}]
          </a>
        ) : (
          <span key={n} className="cite">[{n}]</span>
        )
      })}
    </>
  )
}

function Points({ title, points, urls }: { title: string; points: SourcedPoint[]; urls: Map<number, string> }) {
  if (points.length === 0) return null
  return (
    <>
      <h4>{title}</h4>
      <ul className="points">
        {points.map((p, i) => (
          <li key={i}>
            {p.text} <Cites numbers={p.sources} urls={urls} />
          </li>
        ))}
      </ul>
    </>
  )
}

function List({ title, items, muted }: { title: string; items: string[]; muted?: boolean }) {
  if (items.length === 0) return null
  return (
    <>
      <h4>{title}</h4>
      <ul className={muted ? 'points muted' : 'points'}>
        {items.map((g, i) => (
          <li key={i}>{g}</li>
        ))}
      </ul>
    </>
  )
}

export function BriefBody({ brief }: { brief: Brief }) {
  const urls = new Map(brief.sources.map((s) => [s.n, s.url]))
  if (!hasContent(brief)) return null
  return (
    <div className="brief">
      {brief.summary && <p>{brief.summary}</p>}
      <Points title="What they do" points={brief.product} urls={urls} />
      <Points title="Recent news" points={brief.news} urls={urls} />
      <Points title="Engineering" points={brief.engineering} urls={urls} />
      <Points title="Interview process" points={brief.interviewProcess} urls={urls} />
      {brief.whyYouFit.length > 0 && (
        <>
          <h4>Why you fit</h4>
          <ul className="points">
            {brief.whyYouFit.map((r, i) => (
              <li key={i}>{r.text}</li>
            ))}
          </ul>
          <p className="hint">Each point is checked against your fact bank.</p>
        </>
      )}
      <List title="Worth shoring up" items={brief.gaps} />
      {brief.questionsToExpect.length > 0 && (
        <>
          <h4>Questions to expect</h4>
          <ul className="points">
            {brief.questionsToExpect.map((q, i) => (
              <li key={i}>
                {q.question}
                {q.tip && <div className="small muted">{q.tip}</div>}
              </li>
            ))}
          </ul>
        </>
      )}
      <List title="Questions to ask them" items={brief.questionsToAsk} />
      <List title="Caveats" items={[...brief.caveats, ...brief.warnings]} muted />
      {brief.sources.length > 0 && (
        <>
          <h4>Sources</h4>
          <ol className="sources">
            {brief.sources.map((s) => {
              const href = safeUrl(s.url)
              return (
                <li key={s.n} value={s.n}>
                  {href ? (
                    <a href={href} target="_blank" rel="noopener noreferrer">
                      {s.title || href}
                    </a>
                  ) : (
                    s.title
                  )}
                </li>
              )
            })}
          </ol>
        </>
      )}
    </div>
  )
}
