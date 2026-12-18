import { useState } from 'react'
import { useAuth } from 'react-oidc-context'
import type { AppConfig } from './config'
import { FactsPage } from './pages/FactsPage'
import { PipelinePage } from './pages/PipelinePage'
import { PreferencesPage } from './pages/PreferencesPage'
import { RolesPage } from './pages/RolesPage'

type Tab = 'roles' | 'pipeline' | 'facts' | 'preferences'

const TABS: { id: Tab; label: string }[] = [
  { id: 'roles', label: 'Roles' },
  { id: 'pipeline', label: 'Pipeline' },
  { id: 'facts', label: 'Fact bank' },
  { id: 'preferences', label: 'Preferences' },
]

export default function App({ config }: { config: AppConfig }) {
  const auth = useAuth()
  const [tab, setTab] = useState<Tab>('roles')

  if (auth.isLoading) {
    return (
      <div className="center">
        <p className="muted">Loading…</p>
      </div>
    )
  }

  if (auth.error) {
    return (
      <div className="center">
        <h1>Job Copilot</h1>
        <p className="error">Sign-in problem: {auth.error.message}</p>
        <button onClick={() => void auth.signinRedirect()}>Try again</button>
      </div>
    )
  }

  if (!auth.isAuthenticated) {
    return (
      <div className="center">
        <h1>Job Copilot</h1>
        <p className="muted">Your facts and preferences, used by agents to find and prepare for the right roles.</p>
        <button className="primary" onClick={() => void auth.signinRedirect()}>
          Sign in
        </button>
      </div>
    )
  }

  const signOut = () => {
    // Cognito's logout endpoint ends the hosted-UI session too.
    const redirect = encodeURIComponent(`${window.location.origin}/`)
    void auth.removeUser().then(() => {
      window.location.href = `https://${config.cognitoDomain}/logout?client_id=${config.clientId}&logout_uri=${redirect}`
    })
  }

  return (
    <div className="shell">
      <header>
        <strong>Job Copilot</strong>
        <nav>
          {TABS.map((t) => (
            <button key={t.id} className={tab === t.id ? 'tab active' : 'tab'} onClick={() => setTab(t.id)}>
              {t.label}
            </button>
          ))}
        </nav>
        <span className="spacer" />
        <span className="muted small">{auth.user?.profile['cognito:username'] as string | undefined}</span>
        <button onClick={signOut}>Sign out</button>
      </header>
      <main>
        {tab === 'roles' && <RolesPage onOpenPipeline={() => setTab('pipeline')} />}
        {tab === 'pipeline' && <PipelinePage />}
        {tab === 'facts' && <FactsPage />}
        {tab === 'preferences' && <PreferencesPage />}
      </main>
    </div>
  )
}
