# Job Copilot

A personal job-hunt copilot: a daily role scout, email-driven stage tracking with alerts,
automatic company briefs, and outreach drafts. All of it is grounded in a verified fact bank.

```
infra/     CDK app (TypeScript)
backend/   Python: API (FastAPI), read-only MCP server, scheduled and event-driven jobs (the scout is implemented; mail and brief handlers are still placeholders)
web/       React app (Vite + TypeScript): roles, pipeline, fact bank, preferences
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

## Build and deploy the web app

```
cd web
npm install
npm run build        # writes web/dist, which the Web stack uploads
cd ../infra
npx cdk deploy --all
```

The Cognito ids reach the browser through `/config.json`, which the Web stack writes at deploy time.
Nothing is baked into the build. For `npm run dev`, copy `web/public/config.example.json` to
`web/public/config.json` and fill in the ids from the Backend stack outputs. `/api` is proxied to the
deployed site, and `http://localhost:5173/auth/callback` is already a registered callback.

## Backend tests

```
cd backend
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.dev.txt
pytest
```

## The role scout

Runs twice on weekdays and once on weekend days, and whenever you press **Scan now** in the Roles tab.
The times come from `scoutHourUtc` (12 means about 7am and 3pm Eastern on weekdays, 9am on weekends).

### Discovery (finding companies you didn't list)

Greenhouse, Lever and Ashby only expose one company's board at a time, so each scan also searches the web
with Tavily, restricted to those job-board hosts plus a few that publish single postings (Workable,
SmartRecruiters, Jobvite, Rippling, Gem, Polymer, Work at a Startup, Built In):

- A result on Greenhouse, Lever or Ashby reveals a company's board token. The company is saved under
  "Found by search" in Preferences and its whole board is scanned from then on. Press **Watch** to move it
  to your watchlist, or **Ignore** to stop scanning it and dismiss its new roles.
- A result on the other hosts becomes a single posting, scored from the page text. The model fills in the
  company and title, and marks pages that are not an open posting (these are stored as dismissed so they
  are not scored again).
- Queries are every combination of your target roles, locations and discovery search words, in a fixed
  order. Each scan runs the next 8 and remembers its place, so over a few weeks all of them run.
- Cost control: 1 credit per search, 8 searches per scan is about 420 credits a month, and discovery stops
  at 600 credits a month (`TAVILY_MONTHLY_CREDITS`). At most 150 discovered companies are tracked.

Put your Tavily key in the `searchApiKey` field of the `job-copilot/keys` secret (Secrets Manager, Retrieve
secret value, Edit). Without it the scout still scans your watchlist and says discovery is off.

1. Reads the public boards (Greenhouse, Lever, Ashby) of your watchlist and of discovered companies (below).
2. Drops obvious misses without any model call: title not matching a target role, a word from
   "Skip titles containing", wrong location, already seen, older than "Max posting age" (undated web finds are kept), or a posting that asks for more years of
   experience than "Max years required" (stored as dismissed, so it is not fetched again).
3. Scores the rest with Bedrock (`bedrockModelId`) against your preferences and fact bank, at most
   `SCOUT_MAX_SCORED` (60) model calls per scan. Order: your watchlist and discovered finds mixed 3:2,
   newest first (the last 2 days go before anything older), round-robin across companies inside each age band
   so one big board can't use the whole budget, and entry-level titles first when "Max years required" is 3 or less. If 8 scoring calls fail in a row the scan stops and
   shows the error under the scan bar. Each reason must cite fact ids, and reasons that
   fail `verify_claims` are dropped before saving.
4. Saves postings (kept 90 days). Roles scoring 80 or more are emailed as one digest.

The Roles tab is the inbox: ranked roles with the reasons, concerns and the facts used, plus Track
(adds it to the Pipeline) and Dismiss. Notes from the last scan (a bad board token, an empty fact bank,
roles waiting for the next scan) appear under the scan bar.

Starter preferences with verified board tokens are in `backend/seed/preferences.json`. To load them
(this replaces saved preferences, so do it once):

```
cd backend
pip install boto3 pydantic
python scripts/seed_preferences.py --table <PipelineTableName>   # the Data stack prints it as an output
```

To load the starter facts from your resume (safe to run twice; the Data stack prints `FactsTableName`):

```
python scripts/seed_facts.py --table <FactsTableName>
```

Use an inference profile id for `bedrockModelId` in `infra/cdk.json`: `us.anthropic.claude-sonnet-5` (US
regions) or `global.anthropic.claude-sonnet-5`. The bare `anthropic.claude-sonnet-5` is rejected in most regions.

## Fact bank and the MCP server

Facts are plain CRUD in the web app, typed by you. Agents and Claude only read them.

| MCP tool | What it does |
|---|---|
| `search_facts`, `get_fact`, `list_facts` | Read facts (weighted keyword search, filter by type and tag) |
| `get_preferences` | Target roles, locations, deal breakers, watchlist |
| `verify_claims` | Checks that each claim cites real fact ids and that its numbers appear in those facts |

To connect Claude: Settings, Connectors, add a custom connector with URL `https://jobs.htytun.com/mcp`
and an `Authorization: Bearer <mcpApiKey>` header (the key is in the `job-copilot/keys` secret).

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

- Both Function URLs are public by design. The API verifies Cognito access tokens (group `owner` maps to
  your profile, `demo` to the fictional demo profile) and the MCP server verifies the bearer key, both in
  application code.
- SMS alerts are deferred. When ready: register a toll-free number, verify your phone in the SNS SMS
  sandbox, then add an SMS subscription to the alerts topic with a filter policy on `severity`.
- The budget is account-wide, not filtered to this project.
