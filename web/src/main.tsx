import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { AuthProvider } from 'react-oidc-context'
import type { AuthProviderProps } from 'react-oidc-context'
import './index.css'
import App from './App.tsx'
import { loadConfig } from './config.ts'
import type { AppConfig } from './config.ts'
import { applyTheme, storedTheme } from './lib/theme.ts'

applyTheme(storedTheme()) // before the first paint, so a saved dark choice does not flash light

function oidcSettings(config: AppConfig): AuthProviderProps {
  return {
    authority: `https://cognito-idp.${config.region}.amazonaws.com/${config.userPoolId}`,
    client_id: config.clientId,
    redirect_uri: `${window.location.origin}/auth/callback`,
    response_type: 'code',
    scope: 'openid email profile',
    automaticSilentRenew: true,
    // Remove ?code=...&state=... from the address bar after the redirect back.
    onSigninCallback: () => window.history.replaceState({}, document.title, '/'),
  }
}

const root = createRoot(document.getElementById('root')!)

loadConfig().then(
  (config) =>
    root.render(
      <StrictMode>
        <AuthProvider {...oidcSettings(config)}>
          <App config={config} />
        </AuthProvider>
      </StrictMode>,
    ),
  (error: Error) =>
    root.render(
      <div className="center">
        <h1>Job Copilot</h1>
        <p className="error">{error.message}</p>
      </div>,
    ),
)
