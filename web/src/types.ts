export const FACT_TYPES = ['experience', 'project', 'skill', 'achievement', 'education', 'story'] as const
export type FactType = (typeof FACT_TYPES)[number]

export interface FactInput {
  type: FactType
  title: string
  text: string
  details: string
  org: string
  startDate: string
  endDate: string
  tags: string[]
}

export interface Fact extends FactInput {
  factId: string
  createdAt: string
  updatedAt: string
}

export const ATS_OPTIONS = ['greenhouse', 'lever', 'ashby', 'other'] as const
export type Ats = (typeof ATS_OPTIONS)[number]

export interface WatchCompany {
  name: string
  ats: Ats
  boardToken: string
}

export const REMOTE_OPTIONS = ['any', 'remote', 'hybrid', 'onsite'] as const
export type RemotePreference = (typeof REMOTE_OPTIONS)[number]

export interface Preferences {
  targetRoles: string[]
  locations: string[]
  remotePreference: RemotePreference
  minSalary: number | null
  dealBreakers: string[]
  avoidTitleWords: string[]
  discoveryKeywords: string[]
  maxYearsExperience: number | null
  maxPostingAgeDays: number | null
  watchlist: WatchCompany[]
  notes: string
}

export interface Me {
  profileId: string
  username: string
  groups: string[]
}

export interface Reason {
  text: string
  factIds: string[]
}

export type PostingStatus = 'new' | 'tracked' | 'dismissed'

export interface Posting {
  postingKey: string
  company: string
  title: string
  location: string
  workplace: 'remote' | 'hybrid' | 'onsite' | ''
  url: string
  ats: string
  postedAt: string
  salary: string
  score: number
  summary: string
  reasons: Reason[]
  concerns: string[]
  status: PostingStatus
  appId: string | null
  firstSeenAt: string
  source: 'watchlist' | 'discovered' | 'web'
  companyKey: string
}

export interface ScanStatus {
  state: 'idle' | 'running' | 'done' | 'error'
  startedAt: string
  finishedAt: string
  companies: number
  postingsSeen: number
  candidates: number
  scored: number
  skipped: number
  strong: number
  searches: number
  newCompanies: number
  webResults: number
  warnings: string[]
}

export interface DiscoveredCompany {
  companyKey: string
  ats: 'greenhouse' | 'lever' | 'ashby'
  token: string
  name: string
  status: 'active' | 'watched' | 'ignored'
  firstSeenAt: string
  lastSeenAt: string
  hits: number
  sampleTitle: string
  sampleUrl: string
  note: string
}

export const STAGES = ['saved', 'applied', 'screen', 'interview', 'offer', 'rejected', 'withdrawn'] as const
export type Stage = (typeof STAGES)[number]

export interface ApplicationInput {
  company: string
  title: string
  url: string
  stage: Stage
  notes: string
}

export interface StageEvent {
  stage: Stage
  at: string
  source: 'manual' | 'email' | 'scout'
}

export interface Application extends ApplicationInput {
  appId: string
  postingKey: string | null
  createdAt: string
  updatedAt: string
  history: StageEvent[]
}
