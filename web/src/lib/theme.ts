export type Theme = 'auto' | 'light' | 'dark'

const KEY = 'jobcopilot-theme'

/** The saved choice. Storage can be blocked, so every access is guarded and "auto" (follow the system) is the fallback. */
export function storedTheme(): Theme {
  try {
    const value = window.localStorage.getItem(KEY)
    return value === 'light' || value === 'dark' ? value : 'auto'
  } catch {
    return 'auto'
  }
}

export function applyTheme(theme: Theme): void {
  const root = document.documentElement
  if (theme === 'auto') root.removeAttribute('data-theme')
  else root.setAttribute('data-theme', theme)
  try {
    if (theme === 'auto') window.localStorage.removeItem(KEY)
    else window.localStorage.setItem(KEY, theme)
  } catch {
    // The choice still applies for this visit.
  }
}

export const NEXT_THEME: Record<Theme, Theme> = { auto: 'light', light: 'dark', dark: 'auto' }
export const THEME_LABEL: Record<Theme, string> = { auto: 'Theme: follows your system', light: 'Theme: light', dark: 'Theme: dark' }
export const THEME_ICON: Record<Theme, string> = { auto: '◐', light: '☀', dark: '☾' }
