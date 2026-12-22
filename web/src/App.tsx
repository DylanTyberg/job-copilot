import { useState } from 'react'
import { useAuth } from 'react-oidc-context'
import type { AppConfig } from './config'
import { GemMark } from './components/GemMark'
import { applyTheme, NEXT_THEME, storedTheme, THEME_ICON, THEME_LABEL, type Theme } from './lib/theme'
import { ExamplesPage } from './pages/ExamplesPage'
import { FactsPage } from './pages/FactsPage'
import { JobsPage } from './pages/JobsPage'
import { PreferencesPage } from './pages/PreferencesPage'

type Tab = 'jobs' | 'examples' | 'facts' | 'preferences'

const TABS: { id: Tab; label: string }[] = [
  { id: 'jobs', label: 'Jobs' },
  { id: 'examples', label: 'Examples' },
  { id: 'facts', label: 'Fact bank' },
  { id: 'preferences', label: 'Preferences' },
]

export default function App({ config }: { config: AppConfig }) {
  const auth = useAuth()
  const [tab, setTab] = useState<Tab>('jobs')
  const [theme, setTheme] = useState<Theme>(storedTheme)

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
        <h1><GemMark className="gemmark" /> Job Copilot</h1>
        <p className="error">Sign-in problem: {auth.error.message}</p>
        <button onClick={() => void auth.signinRedirect()}>Try again</button>
      </div>
    )
  }

  if (!auth.isAuthenticated) {
    return (
      <div className="center">
        <h1><GemMark className="gemmark" /> Job Copilot</h1>
        <p className="muted">Your facts and preferences, used by agents to find and prepare for the right roles.</p>
        <button className="primary" onClick={() => void auth.signinRedirect()}>
          Sign in
        </button>
      </div>
    )
  }

  const username = String(auth.user?.profile['cognito:username'] ?? '')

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
        <div className="brand">
          <GemMark />
          <span>Job Copilot</span>
        </div>
        <nav>
          {TABS.map((t) => (
            <button key={t.id} className={tab === t.id ? 'tab active' : 'tab'} onClick={() => setTab(t.id)}>
              {t.label}
            </button>
          ))}
        </nav>
        <span className="spacer" />
        <button
          className="ghost"
          title={`${THEME_LABEL[theme]} (click to change)`}
          aria-label={THEME_LABEL[theme]}
          onClick={() => {
            const next = NEXT_THEME[theme]
            applyTheme(next)
            setTheme(next)
          }}
        >
          {THEME_ICON[theme]}
        </button>
        <span className="avatar" title={username}>{username.slice(0, 1) || '?'}</span>
        <button className="ghost" onClick={signOut}>Sign out</button>
      </header>
      <main className={tab === 'jobs' ? 'wide' : undefined}>
        {tab === 'jobs' && <JobsPage />}
        {tab === 'examples' && <ExamplesPage />}
        {tab === 'facts' && <FactsPage />}
        {tab === 'preferences' && <PreferencesPage />}
      </main>
    </div>
  )
}
