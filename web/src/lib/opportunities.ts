import type { Application, Posting, Stage } from '../types'

/** Where an opportunity is: a role the scout found, an application stage, or dismissed. */
export type StageKey = 'found' | Stage | 'dismissed'

export interface Opportunity {
  key: string // the posting key, or "app:<id>" for an application with no role behind it
  company: string
  title: string
  stage: StageKey
  posting?: Posting
  app?: Application
}

/** Same rule as the backend's brief_id, so a company finds its brief. */
export function companySlug(company: string): string {
  const slug = company
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .replace(/-(inc|llc|ltd|corp|co)$/, '')
  return slug.slice(0, 60) || 'company'
}

/** Joins roles and applications. A tracked role and its application become one opportunity. */
export function buildOpportunities(postings: Posting[], apps: Application[]): Opportunity[] {
  const byId = new Map(apps.map((a) => [a.appId, a]))
  const claimed = new Set<string>()
  const out: Opportunity[] = []
  for (const p of postings) {
    const app = p.appId ? byId.get(p.appId) : undefined
    if (app) claimed.add(app.appId)
    const stage: StageKey = p.status === 'dismissed' ? 'dismissed' : app ? app.stage : p.status === 'tracked' ? 'saved' : 'found'
    out.push({ key: p.postingKey, company: p.company, title: p.title, stage, posting: p, app })
  }
  for (const a of apps) {
    if (claimed.has(a.appId)) continue
    out.push({ key: `app:${a.appId}`, company: a.company, title: a.title, stage: a.stage, app: a })
  }
  return out
}

const RANK: Record<StageKey, number> = {
  offer: 0, interview: 1, screen: 2, applied: 3, saved: 4, found: 5, rejected: 6, withdrawn: 7, dismissed: 8,
}

export type SortBy = 'score' | 'priority' | 'newest'

/** Further along first, then the best fit. Priority adds the free ranking points; newest puts the latest finds first. */
export function compareOpportunities(sortBy: SortBy) {
  const value = (o: Opportunity) => (o.posting ? o.posting.score + (sortBy === 'priority' ? o.posting.points : 0) : 0)
  const seen = (o: Opportunity) => o.posting?.firstSeenAt ?? ''
  return (a: Opportunity, b: Opportunity) =>
    RANK[a.stage] - RANK[b.stage] || (sortBy === 'newest' ? seen(b).localeCompare(seen(a)) : 0) || value(b) - value(a)
}

export const CLOSED: StageKey[] = ['rejected', 'withdrawn']

export function isActive(o: Opportunity): boolean {
  return o.stage !== 'dismissed' && !CLOSED.includes(o.stage)
}
