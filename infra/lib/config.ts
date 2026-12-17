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
    apiReservedConcurrency: optNum('apiReservedConcurrency'),
    mcpReservedConcurrency: optNum('mcpReservedConcurrency'),
  };
}
