export const FACT_TYPES = ['experience', 'project', 'skill', 'achievement', 'education', 'story', 'goal', 'preference', 'interest'] as const
export type FactType = (typeof FACT_TYPES)[number]
/** What you want rather than what you have done. Used to judge fit, never as a claim about you. */
export const WANT_TYPES: readonly FactType[] = ['goal', 'preference', 'interest']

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

export const ATS_OPTIONS = ['greenhouse', 'lever', 'ashby', 'smartrecruiters', 'workable', 'other'] as const
export type Ats = (typeof ATS_OPTIONS)[number]

export interface WatchCompany {
  name: string
  ats: Ats
  boardToken: string
}

export const REMOTE_OPTIONS = ['any', 'remote', 'hybrid', 'onsite'] as const
export type RemotePreference = (typeof REMOTE_OPTIONS)[number]

export interface BoostWord {
  word: string
  points: number
}

export interface Weights {
  titleBoosts: BoostWord[]
  targetRole: number
  mustHaveEach: number
  mustHaveMax: number
  niceToHaveEach: number
  niceToHaveMax: number
  posted2Days: number
  posted4Days: number
  watchlist: number
  older60Days: number
  older120Days: number
  levelOpen: number
  levelClosed: number
}

export type DismissReason = 'too_senior' | 'wrong_stack' | 'wrong_location' | 'not_interested' | 'other'

export const DISMISS_REASONS: { value: DismissReason; label: string }[] = [
  { value: 'too_senior', label: 'Too senior' },
  { value: 'wrong_stack', label: 'Wrong stack' },
  { value: 'wrong_location', label: 'Wrong location' },
  { value: 'not_interested', label: 'Not interested' },
  { value: 'other', label: 'Other' },
]

export interface Preferences {
  targetRoles: string[]
  locations: string[]
  remotePreference: RemotePreference
  minSalary: number | null
  dealBreakers: string[]
  avoidTitleWords: string[]
  broadTitles: boolean
  levelCheck: boolean
  boardShare: number
  alertShare: number
  perCompany: number
  discoveryKeywords: string[]
  maxYearsExperience: number | null
  maxPostingAgeDays: number | null
  mustHave: string[]
  niceToHave: string[]
  avoidKeywords: string[]
  weights: Weights
  profile: string
  outreachAuto: boolean
  outreachMinScore: number
  outreachStyle: string
  signature: string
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
  source: 'watchlist' | 'discovered' | 'web' | 'alert' | 'adzuna'
  companyKey: string
  points: number
  signals: string[]
  dismissReason: string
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
  funnel?: Record<string, number>
  dropped?: Record<string, string[]>
  spentMicros: number // millionths of a dollar
  monthSpentMicros: number
  monthBudgetMicros: number // 0 means no limit
  warnings: string[]
}

export interface TryInput {
  url?: string
  text?: string
  company?: string
  title?: string
}

export interface TryResult {
  company: string
  title: string
  url: string
  points: number
  signals: string[]
  wouldBeSkipped: string[]
  assessment: {
    score: number
    summary: string
    reasons: { text: string; factIds: string[] }[]
    concerns: string[]
    dealBreaker: boolean
    notAPosting: boolean
  }
  factsShown: { factId: string; title: string }[]
  costMicros: number
}

export interface DiscoveredCompany {
  companyKey: string
  ats: 'greenhouse' | 'lever' | 'ashby' | 'smartrecruiters' | 'workable'
  token: string
  name: string
  status: 'active' | 'watched' | 'ignored'
  firstSeenAt: string
  lastSeenAt: string
  hits: number
  sampleTitle: string
  sampleUrl: string
  note: string
  origin?: 'search' | 'harvest'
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

export type MailCategory =
  | 'application_received' | 'interview_invite' | 'assessment' | 'rejection' | 'offer'
  | 'recruiter_outreach' | 'status_update' | 'other_job_related' | 'not_job_related'

export interface MailItem {
  mailId: string
  receivedAt: string
  sender: string
  subject: string
  category: MailCategory
  summary: string
  company: string
  jobTitle: string
  appId: string | null
  stage: Stage | null
  status: 'applied' | 'review' | 'dismissed' | 'ignored'
  note: string
  actionNeeded: boolean
  deadline: string
  confidence: 'low' | 'medium' | 'high'
}

export interface SourcedPoint {
  text: string
  sources: number[]
}

export interface BriefSource {
  n: number
  title: string
  url: string
}

export interface Brief {
  briefId: string
  company: string
  role: string
  appId: string | null
  trigger: 'manual' | 'stage'
  status: 'running' | 'ready' | 'failed'
  requestedAt: string
  finishedAt: string
  error: string
  summary: string
  product: SourcedPoint[]
  news: SourcedPoint[]
  engineering: SourcedPoint[]
  interviewProcess: SourcedPoint[]
  whyYouFit: { text: string; factIds: string[] }[]
  gaps: string[]
  questionsToExpect: { question: string; tip: string }[]
  questionsToAsk: string[]
  caveats: string[]
  sources: BriefSource[]
  searches: number
  warnings: string[]
}

export interface BriefRequest {
  company: string
  role?: string
  appId?: string | null
}

export type OutreachHandled = 'new' | 'contacted' | 'skipped'

export interface Contact {
  name: string
  title: string
  kind: 'recruiter' | 'hiring_manager' | 'leader' | 'engineer' | 'other'
  email: string
  emailConfidence: number
  emailVerified: boolean
  profileUrl: string
  source: 'hunter' | 'web'
  sourceUrl: string
}

export interface OutreachDraft {
  contactName: string
  contactTitle: string
  email: string
  profileUrl: string
  subject: string
  body: string
  linkedinNote: string
  factIds: string[]
  angle: string
}

export interface Outreach {
  outreachId: string
  postingKey: string
  company: string
  title: string
  url: string
  score: number
  status: 'running' | 'ready' | 'failed'
  handled: OutreachHandled
  trigger: 'scan' | 'manual'
  contactSource: 'hunter' | 'web' | 'none'
  contacts: Contact[]
  drafts: OutreachDraft[]
  requestedAt: string
  finishedAt: string
  error: string
  attempts: number
  costMicros: number
  warnings: string[]
}

export interface Example {
  exampleId: string
  company: string
  title: string
  url: string
  location: string
  workplace: string
  yourScore: number
  pros: string[]
  cons: string[]
  note: string
  textLength: number
  modelScore: number | null
  modelSummary: string
  modelReasons: Reason[]
  modelConcerns: string[]
  dealBreaker: boolean
  wouldBeSkipped: string[]
  createdAt: string
  scoredAt: string
}

export interface ExampleInput {
  url?: string
  text?: string
  company?: string
  title?: string
  yourScore: number
  pros?: string[]
  cons?: string[]
  note?: string
}
