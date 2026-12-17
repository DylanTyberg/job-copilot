# Job Copilot

A personal job-hunt copilot: a daily role scout, email-driven stage tracking with alerts,
automatic company briefs, and outreach drafts. All of it is grounded in a verified fact bank.

```
infra/     CDK app (TypeScript)
backend/   Python: API, MCP server, scheduled and event-driven jobs (placeholders for now)
web/       React app (not started; the Web stack serves a placeholder until web/dist exists)
evals/
```

## Stacks

| Stack | Contents |
|---|---|
| `JobCopilot-Data` | 4 DynamoDB tables (facts, pipeline, postings, checkpoints), documents bucket, secret |
| `JobCopilot-Backend` | 5 Lambdas, daily schedule, Cognito, inbound email (SES to S3), SNS alerts topic, dead letter queue |
| `JobCopilot-Web` | CloudFront on `jobs.htytun.com`: React app at `/`, API at `/api/*`, MCP server at `/mcp` |
| `JobCopilot-Guardrails` | Monthly budget, Lambda error alarms, dead letter queue alarm |

Everything deploys to `us-east-1`.

## Configure (infra/cdk.json, under "context")

| Key | What to put |
|---|---|
| `hostedZoneId` | Route 53 zone id for htytun.com: `aws route53 list-hosted-zones-by-name --dns-name htytun.com` |
| `alertEmail` | Where alerts and budget warnings go. SNS will send a confirmation email to click. |
| `bedrockModelId` | The Bedrock model or inference profile id the agents call |
| `apiReservedConcurrency`, `mcpReservedConcurrency` | Leave `null` until your account's Lambda concurrency quota allows reserving |

## Commands (run in infra/)

```
npm install
npx tsc                 # type-check
npx jest                # infrastructure tests
npx cdk synth           # needs CDK_DEFAULT_ACCOUNT set to any 12-digit id if you have no AWS credentials
npx cdk bootstrap       # once per account and region
npx cdk deploy --all
```

Docker must be running when you deploy: the Lambda images are built locally (arm64).

## One-time manual steps after the first deploy

1. Confirm Bedrock model access in the console.
2. Activate the inbound email rule set (only one can be active):
   `aws ses set-active-receipt-rule-set --rule-set-name job-copilot-inbound`
3. Fill in the secret `job-copilot/keys` (Hunter, search API, Langfuse). `mcpApiKey` is generated for you.
4. In Gmail, add a forwarding address `jobs@inbox.htytun.com`. Gmail's confirmation email lands in
   the mail bucket under `mail/`.
5. Add `https://jobs.htytun.com/mcp` as a custom connector in Claude, sending `mcpApiKey` as a bearer token.
6. Create your Cognito user and add it to the `owner` group.

## Notes

- Both Function URLs are public by design. The API will verify Cognito JWTs and the MCP server
  will verify the bearer key in application code. Neither check exists yet; the handlers are placeholders.
- SMS alerts are deferred. When ready: register a toll-free number, verify your phone in the SNS SMS
  sandbox, then add an SMS subscription to the alerts topic with a filter policy on `severity`.
- The budget is account-wide, not filtered to this project.
