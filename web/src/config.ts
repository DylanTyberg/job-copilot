export interface AppConfig {
  region: string
  userPoolId: string
  clientId: string
  /** Cognito hosted UI domain, e.g. job-copilot-htytun.auth.us-east-1.amazoncognito.com */
  cognitoDomain: string
}

/**
 * Cognito ids are written to /config.json by the CDK Web stack at deploy time,
 * so nothing is hard-coded in the build. For local development, copy
 * public/config.example.json to public/config.json and fill it in.
 */
export async function loadConfig(): Promise<AppConfig> {
  let config: Partial<AppConfig>
  try {
    const response = await fetch('/config.json', { cache: 'no-store' })
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    config = await response.json()
  } catch (error) {
    throw new Error(
      `Could not load /config.json (${error instanceof Error ? error.message : error}). ` +
        'Deployed sites get it from the CDK Web stack; locally, copy public/config.example.json.',
    )
  }
  for (const key of ['region', 'userPoolId', 'clientId', 'cognitoDomain'] as const) {
    if (!config[key]) throw new Error(`/config.json is missing "${key}"`)
  }
  return config as AppConfig
}
