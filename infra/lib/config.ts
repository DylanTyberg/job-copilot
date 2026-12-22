import * as cdk from 'aws-cdk-lib/core';

export interface AppConfig {
  /** Prefix for stack names, e.g. "JobCopilot" */
  readonly prefix: string;
  /** Apex domain that already lives in Route 53, e.g. "htytun.com" */
  readonly domainName: string;
  /** Web app domain, e.g. "jobs.htytun.com" */
  readonly appDomain: string;
  /** Inbound mail domain, e.g. "inbox.htytun.com" (kept off the apex so existing mail is untouched) */
  readonly mailDomain: string;
  readonly hostedZoneId: string;
  readonly alertEmail: string;
  readonly monthlyBudgetUsd: number;
  /** Profile that real data is stored under. The demo candidate uses a different profileId. */
  readonly defaultProfileId: string;
  readonly bedrockModelId: string;
  readonly scoutHourUtc: number;
  /** false switches the scheduled scans off. The Scan now button still works. */
  readonly scoutEnabled: boolean;
  /** Most postings the model scores per scan. Lower it while developing to cap Bedrock spend. */
  readonly scoutMaxScored: number;
  /** Hard monthly limit on model spend in US dollars, counted from real token usage. The scout stops at it. 0 means no limit. */
  readonly modelMonthlyBudgetUsd: number;
  /** What your model costs per million tokens, used to turn token counts into dollars. Defaults are Sonnet 4.6 list prices. */
  readonly modelInputUsdPerMTok: number;
  readonly modelOutputUsdPerMTok: number;
  /** Model for the entry-level check of each description. Empty means the scoring model. A small, cheap model (Haiku class) is plenty. */
  readonly classifierModelId: string;
  /** What that model costs per million tokens. Empty (0) means the scoring model's prices. */
  readonly classifierInputUsdPerMTok: number;
  readonly classifierOutputUsdPerMTok: number;
  /** Most roles sent to the classifier per scan. Each role is judged once and then remembered. */
  readonly classifierMaxPerRun: number;
  /** Tavily searches per scan, 1 credit each. 0 turns discovery off. */
  readonly discoveryQueriesPerRun: number;
  /** Adzuna searches per scan. 0 turns Adzuna off. The free plan allows far more than the default uses. */
  readonly adzunaCallsPerRun: number;
  /** Hunter lookups per month for outreach contacts. Hunter's free plan has about 50 credits, so the default leaves room. */
  readonly hunterMonthlyCalls: number;
  /** Most roles that get contacts and drafts in one run. Each costs about two cents of model spend. */
  readonly outreachMaxPerRun: number;
  /** Leave undefined until the account's Lambda concurrency quota allows reserving. */
  readonly apiReservedConcurrency?: number;
  readonly mcpReservedConcurrency?: number;
}

export function loadConfig(app: cdk.App): AppConfig {
  const str = (key: string): string => {
    const value = app.node.tryGetContext(key);
    if (typeof value !== 'string' || value.length === 0) {
      throw new Error(`Missing string context value "${key}". Set it in cdk.json or pass -c ${key}=...`);
    }
    return value;
  };
  const num = (key: string, fallback: number): number => {
    const value = app.node.tryGetContext(key);
    return typeof value === 'number' ? value : fallback;
  };
  const optStr = (key: string): string => {
    const value = app.node.tryGetContext(key);
    return typeof value === 'string' ? value : '';
  };
  const optNum = (key: string): number | undefined => {
    const value = app.node.tryGetContext(key);
    return typeof value === 'number' ? value : undefined;
  };

  const domainName = str('domainName');
  return {
    prefix: str('prefix'),
    domainName,
    appDomain: `${str('appSubdomain')}.${domainName}`,
    mailDomain: `${str('mailSubdomain')}.${domainName}`,
    hostedZoneId: str('hostedZoneId'),
    alertEmail: str('alertEmail'),
    monthlyBudgetUsd: num('monthlyBudgetUsd', 25),
    defaultProfileId: str('defaultProfileId'),
    bedrockModelId: str('bedrockModelId'),
    scoutHourUtc: num('scoutHourUtc', 12),
    scoutEnabled: app.node.tryGetContext('scoutEnabled') !== false,
    scoutMaxScored: num('scoutMaxScored', 30),
    modelMonthlyBudgetUsd: num('modelMonthlyBudgetUsd', 15),
    modelInputUsdPerMTok: num('modelInputUsdPerMTok', 3),
    modelOutputUsdPerMTok: num('modelOutputUsdPerMTok', 15),
    classifierModelId: optStr('classifierModelId'),
    classifierInputUsdPerMTok: num('classifierInputUsdPerMTok', 0),
    classifierOutputUsdPerMTok: num('classifierOutputUsdPerMTok', 0),
    classifierMaxPerRun: num('classifierMaxPerRun', 200),
    discoveryQueriesPerRun: num('discoveryQueriesPerRun', 8),
    adzunaCallsPerRun: num('adzunaCallsPerRun', 8),
    hunterMonthlyCalls: num('hunterMonthlyCalls', 40),
    outreachMaxPerRun: num('outreachMaxPerRun', 10),
    apiReservedConcurrency: optNum('apiReservedConcurrency'),
    mcpReservedConcurrency: optNum('mcpReservedConcurrency'),
  };
}
