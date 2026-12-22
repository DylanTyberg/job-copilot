import { useMemo } from 'react'
import { useAuth } from 'react-oidc-context'
import type { Application, Brief, BriefRequest, ApplicationInput, DiscoveredCompany, Fact, FactInput, MailItem, Me, Posting, PostingStatus, Preferences, ScanStatus, TryInput, TryResult, DismissReason, Outreach, OutreachHandled, Example, ExampleInput } from './types'

export class ApiError extends Error {
  status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

/** FastAPI returns either {detail: "text"} or {detail: [{loc, msg}, ...]}. Make both readable. */
function describeError(body: unknown, fallback: string): string {
  const detail = (body as { detail?: unknown } | null)?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail
      .map((d: { loc?: unknown[]; msg?: string }) => {
        const field = Array.isArray(d.loc) ? d.loc.filter((p) => p !== 'body').join('.') : ''
        return field ? `${field}: ${d.msg}` : (d.msg ?? '')
      })
      .join('; ')
  }
  return fallback
}

export function useApi() {
  const auth = useAuth()
  const token = auth.user?.access_token
  const signinRedirect = auth.signinRedirect

  return useMemo(() => {
    async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
      const response = await fetch(path, {
        method,
        headers: {
          Authorization: `Bearer ${token ?? ''}`,
          ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
        },
        body: body === undefined ? undefined : JSON.stringify(body),
      })
      if (response.status === 401) {
        // Token expired or invalid: start a fresh sign-in.
        void signinRedirect()
        throw new ApiError(401, 'Your session expired. Signing you in again...')
      }
      if (response.status === 204) return undefined as T
      const data = await response.json().catch(() => null)
      if (!response.ok) throw new ApiError(response.status, describeError(data, `Request failed (${response.status})`))
      return data as T
    }

    return {
      me: () => request<Me>('GET', '/api/me'),
      listFacts: (params: { q?: string; type?: string; tag?: string } = {}) => {
        const query = new URLSearchParams()
        for (const [key, value] of Object.entries(params)) if (value) query.set(key, value)
        const suffix = query.size ? `?${query}` : ''
        return request<Fact[]>('GET', `/api/facts${suffix}`)
      },
      createFact: (fact: FactInput) => request<Fact>('POST', '/api/facts', fact),
      updateFact: (id: string, fact: FactInput) => request<Fact>('PUT', `/api/facts/${id}`, fact),
      deleteFact: (id: string) => request<void>('DELETE', `/api/facts/${id}`),
      getPreferences: () => request<Preferences>('GET', '/api/preferences'),
      savePreferences: (prefs: Preferences) => request<Preferences>('PUT', '/api/preferences', prefs),
      listPostings: (status: PostingStatus) => request<Posting[]>('GET', `/api/postings?status=${status}`),
      dismissPosting: (key: string, reason?: DismissReason) =>
        request<Posting>('POST', `/api/postings/${encodeURIComponent(key)}/dismiss`, reason ? { reason } : undefined),
      deletePosting: (key: string) => request<void>('DELETE', `/api/postings/${encodeURIComponent(key)}`),
      tryPosting: (input: TryInput) => request<TryResult>('POST', '/api/try', input),
      restorePosting: (key: string) => request<Posting>('POST', `/api/postings/${encodeURIComponent(key)}/restore`),
      trackPosting: (key: string) => request<Application>('POST', `/api/postings/${encodeURIComponent(key)}/track`),
      listDiscovered: () => request<DiscoveredCompany[]>('GET', '/api/discovered'),
      watchCompany: (key: string) => request<DiscoveredCompany>('POST', `/api/discovered/${encodeURIComponent(key)}/watch`),
      ignoreCompany: (key: string) => request<DiscoveredCompany>('POST', `/api/discovered/${encodeURIComponent(key)}/ignore`),
      restoreCompany: (key: string) => request<DiscoveredCompany>('POST', `/api/discovered/${encodeURIComponent(key)}/restore`),
      listInbox: (status: 'review' | 'recent' | 'all' = 'recent') => request<MailItem[]>('GET', `/api/inbox?status=${status}`),
      acceptMail: (id: string) => request<MailItem>('POST', `/api/inbox/${encodeURIComponent(id)}/accept`),
      dismissMail: (id: string) => request<MailItem>('POST', `/api/inbox/${encodeURIComponent(id)}/dismiss`),
      listOutreach: () => request<Outreach[]>('GET', '/api/outreach'),
      startOutreach: (postingKey: string) => request<Outreach>('POST', '/api/outreach', { postingKey }),
      sweepOutreach: () => request<{ started: boolean }>('POST', '/api/outreach/sweep'),
      updateOutreach: (id: string, handled: OutreachHandled) =>
        request<Outreach>('PATCH', `/api/outreach/${encodeURIComponent(id)}`, { handled }),
      listExamples: () => request<Example[]>('GET', '/api/examples'),
      addExample: (input: ExampleInput) => request<Example>('POST', '/api/examples', input),
      updateExample: (id: string, body: { yourScore: number; pros: string[]; cons: string[]; note: string }) =>
        request<Example>('PUT', `/api/examples/${encodeURIComponent(id)}`, body),
      rescoreExample: (id: string) => request<Example>('POST', `/api/examples/${encodeURIComponent(id)}/rescore`, {}),
      deleteExample: (id: string) => request<void>('DELETE', `/api/examples/${encodeURIComponent(id)}`),
      listBriefs: () => request<Brief[]>('GET', '/api/briefs'),
      startBrief: (input: BriefRequest) => request<Brief>('POST', '/api/briefs', input),
      deleteBrief: (id: string) => request<void>('DELETE', `/api/briefs/${encodeURIComponent(id)}`),
      getScan: () => request<ScanStatus>('GET', '/api/scan'),
      startScan: () => request<ScanStatus>('POST', '/api/scan'),
      listApplications: () => request<Application[]>('GET', '/api/applications'),
      createApplication: (app: ApplicationInput) => request<Application>('POST', '/api/applications', app),
      updateApplication: (id: string, app: ApplicationInput) => request<Application>('PUT', `/api/applications/${id}`, app),
      deleteApplication: (id: string) => request<void>('DELETE', `/api/applications/${id}`),
    }
  }, [token, signinRedirect])
}
