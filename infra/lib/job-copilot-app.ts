import * as cdk from 'aws-cdk-lib/core';
import { loadConfig } from './config';
import { DataStack } from './data-stack';
import { BackendStack } from './backend-stack';
import { WebStack } from './web-stack';
import { GuardrailsStack } from './guardrails-stack';

/** Wires the four stacks together. Kept out of bin/ so tests can build the same app. */
export function buildApp(app: cdk.App) {
  const config = loadConfig(app);

  // Single region. CloudFront certificates, SES inbound and Bedrock all work in us-east-1.
  const env = { account: process.env.CDK_DEFAULT_ACCOUNT, region: 'us-east-1' };

  cdk.Tags.of(app).add('Project', 'job-copilot');

  const data = new DataStack(app, `${config.prefix}-Data`, { env });
  const backend = new BackendStack(app, `${config.prefix}-Backend`, { env, config, data });
  const web = new WebStack(app, `${config.prefix}-Web`, {
    env,
    config,
    apiUrl: backend.apiUrl,
    mcpUrl: backend.mcpUrl,
    cognito: backend.cognito,
  });
  const guardrails = new GuardrailsStack(app, `${config.prefix}-Guardrails`, {
    env,
    config,
    topic: backend.alertsTopic,
    functions: backend.monitoredFunctions,
    dlq: backend.dlq,
  });

  return { config, data, backend, web, guardrails };
}
