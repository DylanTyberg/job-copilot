import type { Posting } from '../types'

/** Where a role came from. Each source has a gemstone; the CSS class `gem-<gem>` sets the colours. */
export type SourceId = 'ashby' | 'greenhouse' | 'lever' | 'linkedin' | 'jobright' | 'adzuna' | 'web' | 'other'
export type Gem = 'amethyst' | 'emerald' | 'topaz' | 'sapphire' | 'amber' | 'ruby' | 'onyx'

export interface SourceInfo {
  id: SourceId
  label: string
  gem: Gem
  /** Short sentence for the detail pane. */
  note: string
}

export const SOURCES: SourceInfo[] = [
  { id: 'ashby', label: 'Ashby', gem: 'amethyst', note: 'From an Ashby company board, with the full description.' },
  { id: 'greenhouse', label: 'Greenhouse', gem: 'emerald', note: 'From a Greenhouse company board, with the full description.' },
  { id: 'lever', label: 'Lever', gem: 'topaz', note: 'From a Lever company board, with the full description.' },
  { id: 'linkedin', label: 'LinkedIn', gem: 'sapphire', note: 'From a LinkedIn job alert email. Scored from the title, company and place only.' },
  { id: 'jobright', label: 'Jobright', gem: 'amber', note: 'From a Jobright alert email. Scored from the title, company and place only.' },
  { id: 'adzuna', label: 'Adzuna', gem: 'ruby', note: 'From Adzuna. Scored from the title, company, place and a short excerpt.' },
  { id: 'web', label: 'Web', gem: 'ruby', note: 'A single posting found by web search.' },
  { id: 'other', label: 'Other', gem: 'onyx', note: 'From a company board.' },
]

const BY_ID = new Map(SOURCES.map((s) => [s.id, s]))
export const sourceInfo = (id: SourceId): SourceInfo => BY_ID.get(id) ?? SOURCES[SOURCES.length - 1]

/** Which source a saved role came from. The ATS says it for board roles; alert roles are told apart by their key or link. */
export function sourceOf(p: Pick<Posting, 'ats' | 'source' | 'postingKey' | 'url'>): SourceId {
  if (p.ats === 'ashby' || p.ats === 'greenhouse' || p.ats === 'lever') return p.ats
  if (p.ats === 'adzuna' || p.source === 'adzuna') return 'adzuna'
  if (p.ats === 'web' || p.source === 'web') return 'web'
  if (p.ats === 'alert' || p.source === 'alert') {
    const where = `${p.postingKey} ${p.url}`.toLowerCase()
    if (where.includes('jobright')) return 'jobright'
    if (where.includes('linkedin')) return 'linkedin'
    return 'other'
  }
  return 'other'
}

/** The CSS class that sets a row's or pane's gem colours. Roles with no posting behind them (typed in by hand) get none. */
export const gemClass = (id: SourceId | undefined): string => (id ? `gem gem-${sourceInfo(id).gem}` : 'gem gem-onyx')

/** "3d", "5h", "2w": how long ago, in as few characters as possible. Empty when unknown. */
export function shortAge(iso: string, now = Date.now()): string {
  const ms = now - new Date(iso).getTime()
  if (!iso || !Number.isFinite(ms) || ms < 0) return ''
  const hours = Math.floor(ms / 3_600_000)
  if (hours < 1) return 'now'
  if (hours < 24) return `${hours}h`
  const days = Math.floor(hours / 24)
  if (days < 14) return `${days}d`
  if (days < 60) return `${Math.floor(days / 7)}w`
  return `${Math.floor(days / 30)}mo`
}

/** What the free ranking learned about a role, as short chips. Taken from the ranking notes the scan saved. */
export function levelOf(signals: string[]): 'open' | 'closed' | '' {
  if (signals.some((s) => s.startsWith('open to new grads'))) return 'open'
  if (signals.some((s) => s.startsWith('asks for more experience'))) return 'closed'
  return ''
}

/** Salary squeezed for a row: "$150K/yr - $255K/yr" becomes "$150K–255K". Anything unfamiliar is shown as it is. */
export function shortSalary(salary: string): string {
  const s = salary.trim()
  if (!s) return ''
  const range = s.match(/^\$\s?([\d.,]+[KkMm]?)(\/\w+)?\s*-\s*\$\s?([\d.,]+[KkMm]?)(\/\w+)?$/)
  if (range) {
    const [, low, lowUnit, high] = range
    const unit = lowUnit && lowUnit !== '/yr' ? lowUnit : ''
    return low === high ? `$${low}${unit}` : `$${low}–${high}${unit}`
  }
  return s.length > 22 ? `${s.slice(0, 21)}…` : s
}
