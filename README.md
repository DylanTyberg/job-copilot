# Job Copilot

A personal job-hunt copilot: a daily role scout, email-driven stage tracking with alerts,
automatic company briefs, and outreach drafts. All of it is grounded in a verified fact bank.

```
infra/     CDK app (TypeScript)
backend/   Python: API (FastAPI), read-only MCP server, scheduled and event-driven jobs (the scout, the mail processor and the brief agent are implemented)
web/       React app (Vite + TypeScript): roles, pipeline, inbox, briefs, fact bank, preferences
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

Runs twice on weekdays and once on weekend days, and whenever you press **Scan now** on the Jobs page.
The times come from `scoutHourUtc` (12 means about 7am and 3pm Eastern on weekdays, 9am on weekends).

### Discovery (finding companies you didn't list)

Greenhouse, Lever, Ashby, SmartRecruiters and Workable only expose one company's board at a time, so each scan
also searches the web with Tavily, restricted to those job-board hosts plus a few that publish single postings
(Jobvite, Rippling, Gem, Polymer, Work at a Startup). Built In is not searched: most of its pages were closed or gone:

- A result on Greenhouse, Lever, Ashby, SmartRecruiters or Workable reveals a company's board token. The company is saved under
  "Found by search" in Preferences and its whole board is scanned from then on. Press **Watch** to move it
  to your watchlist, or **Ignore** to stop scanning it and dismiss its new roles.
- A result on the other hosts becomes a single posting, scored from the page text. The model fills in the
  company and title, and marks pages that are not an open posting (these are stored as dismissed so they
  are not scored again).
- Queries are every combination of your target roles, locations and discovery search words, in a fixed
  order. Each scan runs the next 8 and remembers its place, so over a few weeks all of them run.
- Cost control: 1 credit per search, 8 searches per scan is about 420 credits a month, and discovery stops
  at 600 credits a month (`TAVILY_MONTHLY_CREDITS`). At most 150 companies found by search are tracked (harvested boards, below, are counted separately).

Put your Tavily key in the `searchApiKey` field of the `job-copilot/keys` secret (Secrets Manager, Retrieve
secret value, Edit). Without it the scout still scans your watchlist and says discovery is off.

The scan is a funnel. Each step is free until the last one:

1. **Read** the public boards (Greenhouse, Lever, Ashby, SmartRecruiters, Workable) of your watchlist and of discovered companies.
2. **Filter** obvious misses: title not matching a target role, a "skip title" word, wrong location, already
   seen, older than "Drop postings older than" (undated web finds are kept, and so are titles that name an early-career
   program). Age is mostly a ranking signal; see "Old postings are marked down, not dropped".
3. **Rank** what is left with points (`backend/jobs/ranking.py`). Defaults, all editable under Preferences:
   a junior, entry level or new grad title +30 (the biggest matching title boost counts once), your first
   target role +15 (3 less for each one after), each must-have technology found +6 (up to 24), each
   nice-to-have +2 (up to 8), posted in the last 2 days +10 (4 days +5), on your watchlist +5. Titles
   and age are known for every posting, so the first cut keeps the best `3 x scoutMaxScored` by those.
4. **Read the descriptions** of that pool (free HTTP), then skip postings that ask for more years than
   "Max years required" or mention one of your "Skip if the posting mentions" phrases (these are stored as
   dismissed, so they are not fetched again), and add the skill points. At most 5 postings per company
   go forward, so one big board cannot use the whole budget.
5. **Score** the top `scoutMaxScored` (default 30) with Bedrock (`bedrockModelId`). The model sees your profile
   card, your preferences, the **12 facts most relevant to that posting** (by tag, organization and title
   words, not the whole fact bank), **all of your goals, preferences and interests** (up to 12, newest first), and
   the posting trimmed to about 4,000 characters. Each reason must cite
   one of the facts it was shown, and reasons that fail the same check as the `verify_claims` MCP tool are
   dropped. If 8 scoring calls fail in a row the scan stops and shows the error under the scan bar.
6. **Save** postings (kept 90 days) with their points and the signals behind them. Roles scoring 80 or more
   are emailed as one digest.

Cost depends on how many distinct new postings reach step 5, not on how often scans run: a posting is
scored once. A call is about 3,000 input and 500 output tokens, so roughly 1.5 cents on Sonnet 4.6.

**Dollar limit.** Bedrock returns token usage on every call. The scout, the mail processor, the briefs and the
Try box add their real cost to one monthly total. The scout stops scoring when the total reaches
`modelMonthlyBudgetUsd` (default 15, `0` means no limit), sizing each batch to what is left. The Jobs page
shows "$X this scan, $Y of $Z this month". Set `modelInputUsdPerMTok` and `modelOutputUsdPerMTok` to your model's
prices if it is not Sonnet 4.6 (defaults 3 and 15).

**Try a posting.** The box at the top of the Jobs page scores any posting you paste (or a Greenhouse, Lever,
Ashby, SmartRecruiters or Workable link) without saving it, and shows the score, the reasons, which facts the model was shown, your
ranking points and signals, and which free filters would have skipped it. Use it to see the effect of
changing a fact or a preference right away. Other links are fetched only if they resolve to public
addresses. Limited to 20 a day and counted against the monthly budget.

**Dismiss reasons.** Dismissing a role asks why (too senior, wrong stack, wrong location, not interested,
other). The reason is kept on the posting, as a record of what you rejected, for evals and tuning.

Roles the scout finds appear on the Jobs page: ranked, with the reasons, concerns and the facts used, plus Track
(adds it to your pipeline) and Dismiss. Notes from the last scan (a bad board token, an empty fact bank,
roles waiting for the next scan) appear under the scan bar.

Starter preferences with verified board tokens are in `backend/seed/preferences.json`. To load them
(this replaces saved preferences, so do it once):

```
cd backend
pip install boto3 pydantic
python scripts/seed_preferences.py --table <PipelineTableName>   # the Data stack prints it as an output
```

If you already have preferences and only want the new search-tuning fields (profile, must-have,
nice-to-have, skip-if-mentioned), add `--merge`. It fills those only where they are empty and changes nothing else:

```
python scripts/seed_preferences.py --table <PipelineTableName> --merge
```

To load the starter facts from your resume (safe to run twice; the Data stack prints `FactsTableName`):

```
python scripts/seed_facts.py --table <FactsTableName>
```

Use an inference profile id for `bedrockModelId` in `infra/cdk.json`, for example
`us.anthropic.claude-sonnet-4-6` (US regions) or `global.anthropic.claude-sonnet-4-6`. The bare
`anthropic.claude-sonnet-4-6` is rejected in most regions. Use whichever model your account has access to;
the IAM policy is scoped to the one model you configure.

## Email and the Jobs page

Forward job emails to `jobs@inbox.htytun.com` (a Gmail filter on the usual senders works well). Each email goes
SES, then S3, then the mail Lambda, which does three things:

1. **Reads it.** Plain text, or the HTML text when the plain part is only a stub. Mail that fails SES's spam or
   virus scan is dropped. Gmail's forwarding confirmation is recognised (sender and subject must both match) and
   its code is sent to your alert email, so you never dig through the S3 bucket.
2. **Labels it.** One model call with a forced tool call returns a category (application received, interview
   invite, assessment, rejection, offer, recruiter outreach, update, other, not job related), the matching
   application from your pipeline, a one-line summary, and any deadline. The email is treated as untrusted data.
3. **Applies fixed rules.** The model only labels. Plain code decides what happens:
   - a matched application moves forward only (never backwards), or to rejected;
   - a low-confidence match, a reopened application, or an email with no matching application waits in the
     Jobs page's **emails to review** strip instead of changing anything;
   - newsletters and digests are ignored without an alert.

Stage moves are recorded in the application's history as coming from email. Moves to screen, interview or offer
email you immediately with `severity=high`. At most 40 emails a day (`MAIL_DAILY_LIMIT`) reach the model, SES
accepts only that one address, and the last 300 records are kept.

### Keeping scan cost down while developing

Three optional values in `infra/cdk.json` (redeploy `JobCopilot-Backend` after changing them):

| Key | Default | Effect |
|---|---|---|
| `scoutEnabled` | `true` | `false` disables the scheduled scans. The Scan now button still works. |
| `scoutMaxScored` | `30` | Most postings the model scores per scan. `1` is a cheap smoke test. |
| `modelMonthlyBudgetUsd` | `15` | Monthly model spend limit. The scout stops at it. `0` means no limit. |
| `modelInputUsdPerMTok`, `modelOutputUsdPerMTok` | `3`, `15` | Your model's prices, to turn token usage into dollars. |
| `discoveryQueriesPerRun` | `8` | Tavily searches per scan. `0` turns discovery off. |
| `hunterMonthlyCalls` | `40` | Hunter lookups per month for outreach contacts (the free plan is small). |
| `outreachMaxPerRun` | `10` | Most roles that get drafts in one run, about two cents each. |

## A bigger watchlist

`backend/seed/watchlist.json` lists about 230 companies on Greenhouse, Lever and Ashby, tagged startup, mid-size or large
(roughly 40% startups, 40% mid-size, 20% large, with many New York and DC-area companies). The board tokens are typed from memory, so
check them before you add them:

```
cd backend
python scripts/add_watchlist.py --table <PipelineTableName>          # fetches every board, changes nothing
python scripts/add_watchlist.py --table <PipelineTableName> --yes    # adds the ones that answered
```

It lists the boards that did not answer (wrong token, or the company moved to another system) and counts each live board's
roles in New York and in the DC area (DC, Northern Virginia, Maryland), so you can see where each company hires. Boards with
neither stay on by default, since roles open and close; `--only-near` skips them. A board that is not found is retried on the other two systems and under the company's name; if it turns up
there it is listed with a sample of its roles, and added only with `--accept-moved`, since the same name can belong to another
company. Companies with their own careers site (Etsy, Peloton and others) cannot be read this way; their roles reach you
through Adzuna and your LinkedIn alerts. The check never changes your location
filter in Preferences. Companies already on your watchlist stay exactly as they are, and nothing
else in your preferences changes. The watchlist holds up to 1,000 companies. Scans stay quick because boards are read in
parallel and only the roles that pass the filters are ranked and scored.

## Where are the entry-level roles?

If scans seem to return mostly mid-level roles, this shows where the entry-level ones are lost. It reads every board you scan,
follows roles that look entry-level (junior, new grad, early career, associate, "Engineer I") through the same steps as a scan,
and changes nothing:

```
cd backend
python scripts/entry_level_report.py --table <PipelineTableName>
```

It counts how many are lost to location, title match, avoid words and the age limit, shows how many more each age limit
(7 to 365 days) would let through, then builds the scoring queue the way a scan does and lists any entry-level roles that were
read but left out. It ends with the average score your entry-level roles have already received compared with the rest. Alert and
Adzuna roles are not included.

## Dumping a scan for analysis

When the funnel looks wrong, this writes everything a scan reads to one zip so it can be studied in detail. It reads every board
you scan, applies the location filter, and for each role that passes it records the description, what each free filter says
(title, avoid words, age, already seen), the years and welcome phrases found, the entry-level rule result, and the ranking points.
Roles the location filter drops are listed with their location and title, with a flag for locations that name no city
("Hybrid", "US", "Remote - US"). It also writes the roles already saved in the app, with their scores. No model is called.

```
cd backend
python scripts/dump_scan.py --table <PipelineTableName>
```

A full run takes a few minutes, because Greenhouse and SmartRecruiters need one request per description. Add `--no-descriptions`
for a quick run. The zip is written to `scan-dump-<date>/`. It holds public job postings and your preferences, and no resume text,
keys or contact details. Job-alert and Adzuna roles are not read, because Adzuna calls use up the monthly allowance.

## Old postings are marked down, not dropped

Boards keep postings open for months, and programs for new graduates keep one posting open until the class is filled, so a
posting's age says little about whether the company is still hiring. A scan treats age as a ranking signal:

- Over 60 days old: 10 points off. Over 120 days old: 20 points off (Preferences, under ranking points).
- Not marked down: a title that names an early-career program (junior, new grad, early career and the other title boosts you set),
  and any role whose description welcomes new grads (see "Is this role open to new grads?").
- "Drop postings older than (days)" in Preferences is only a final cutoff. Set it to 365, or leave it empty for no limit. Titles that
  name an early-career program are kept whatever their age. Postings with no date are always kept.

The freshness points (posted in the last 2 or 4 days) are unchanged.

## Titles that count as software work

With "broad titles" on, a title counts when it looks like engineering work even if it matches none of your target roles. This
covers "Member of Technical Staff" (which is also not treated as a seniority word, so a skip-title word of "staff" no longer
removes it), "Technical Staff", "SDET" and the usual engineer, developer and SRE titles. Assistants, customer and solutions
engineers, developer advocates and relations, writers, designers, legal and finance titles are left out. "Staff+" is read as
"staff". A bare "NY" in a list of offices ("SF, NY, SEA" or "US-NY") counts as New York City, but "Buffalo, NY" and
"Remote - NY" do not.

## Harvesting boards you have never heard of

Greenhouse, Lever and Ashby have no public list of companies, and most small startups are on one of them. `harvest_boards.py`
finds their boards in the Common Crawl index (a free public archive of web pages), keeps the ones with at least one role that fits
you right now, and saves them so every scan reads them:

```
cd backend
python scripts/harvest_boards.py --table <PipelineTableName>            # look only, changes nothing
python scripts/harvest_boards.py --table <PipelineTableName> --yes      # add the boards with fitting roles
```

- It asks the index for pages on boards.greenhouse.io, job-boards.greenhouse.io, jobs.lever.co and jobs.ashbyhq.com, reads the
  company name out of each address, drops the ones you already have, then reads each company's public board. A board is kept
  when it has a role in a place you listed, matching your target roles (or software work, with broad titles on), without a skip-title
  word. Age is ignored. Boards with early-career titles are added first.
- The index is large, so by default it reads a spread of 200 pages per site from each of the 2 newest crawls and prints how much
  of the index that covered (`--max-pages`, `--crawls`; `--max-pages 0` reads everything). It pauses between requests on purpose.
  Ctrl+C keeps what it has found in `harvest-slugs.json`; `--skip-crawl` reuses that file and goes straight to checking boards.
- A site too big for the index to count in one go (it answers 504) is read one starting letter at a time, and a letter that is still too big
  is split again. A 404 just means the index has no pages for that site. `--by-letter` does this for every site from the start.
- Certificates are always checked. If you see a certificate error, the message lists the usual causes (wrong clock, an expired
  certificate on the site, an out-of-date list on your computer). `pip install --upgrade certifi` often fixes the last one, and the
  script uses certifi's list when it is installed. `--ca-bundle` takes a file of trusted certificates.
- `--from-file names.txt` adds boards from anywhere else, one address or `greenhouse:acme` per line.
- Boards added are listed under "Harvested boards" in Preferences, where you can ignore or watch them. They do not count toward
  the 150-company limit for boards found by search.
- Boards change. Run it again now and then with `--recheck`: boards added before are checked again, turned off when nothing fits any
  more, and turned back on when something does. Boards you ignored yourself are left alone.
- The index is weeks or months old, so the newest startups are missing and some boards no longer exist. The script says how
  many it could not find.

A scan then reads many more boards and has far more candidates. Each description is read once and its level is saved for 45 days
(`LEVEL_READS_PER_RUN`, 400 per scan, best-ranked first), so the first scans work through the backlog.

## Moving harvested boards onto your watchlist

Harvested boards are scanned every time, but they sit in their own list. To make the best ones part of your watchlist:

```
cd backend
python scripts/promote_harvested.py --table <PipelineTableName>            # look only
python scripts/promote_harvested.py --table <PipelineTableName> --yes      # move them
```

It takes every active harvested board that had more than 3 fitting roles when it was last checked (`--above 3`), best first, and
adds it to the watchlist. Each one is marked "watched" in the harvested list, so it is scanned once. Boards already on the watchlist
are left alone and nothing else in your preferences changes. The counts come from the last check, so run
`harvest_boards.py --recheck` first if they are old. The watchlist holds up to 1,000 companies.

## Removing a website's saved roles

`remove_site_roles.py` deletes the saved roles whose posting link is on one website (default `builtin.com`), with their outreach
drafts. Roles you tracked are kept unless you add `--include-tracked`.

```
cd backend
python scripts/remove_site_roles.py --table <PipelineTableName>                        # look only
python scripts/remove_site_roles.py --table <PipelineTableName> --host builtin.com --yes
```

## Is this role open to new grads?

Most roles that welcome new graduates are titled just "Software Engineer"; the welcome is in the description. So before ranking, the
scout reads the description of each candidate role (Greenhouse and SmartRecruiters need one extra request per role; Lever, Ashby and
Workable send it with the list) and labels it:

- **open:** it says new grads, recent graduates, early career, entry level, "no prior experience", or asks for 0 to 2 years.
- **closed:** it asks for 4 or more years, or describes senior scope.
- **neutral:** anything unclear, or about 2 to 3 years.

Phrases and the years asked for settle most roles for free. The unclear ones go to a small model in batches of 8, as a short excerpt
(the start of the posting and the sentences about experience, education and level), which costs a fraction of a cent per role. Every
judgement is saved for 45 days, so a role is judged once. Roles from Adzuna and job alerts are judged by the phrases only, on the text
they carry. An open role gets 25 points in the ranking and a closed one loses 25 (both set under Ranking points). The label never
removes a role. The posting text is untrusted: the model only labels it, and fixed code decides what happens next.

In `infra/cdk.json` you can set `classifierModelId` to a small, cheap model you have access to in Bedrock (for example a Haiku model,
with `classifierInputUsdPerMTok` and `classifierOutputUsdPerMTok` set to its prices). Left out, it uses your scoring model. At most
`classifierMaxPerRun` (default 200) roles go to the model per scan, and its cost counts toward your monthly dollar limit. Turn the
whole step off with the checkbox in Preferences.

## One role per company

A scan scores about 30 roles, and "Roles scored per company, per scan" (Preferences, default 1) decides how many of them can
come from one company. At 1, only each company's best role is scored, so the 30 slots go to 30 different companies instead of
a few large boards. A company's other roles are not lost: they are still waiting and the next scan scores the best of what
is left. Descriptions are read for up to three times that many roles per company first, so the "best" is chosen on the full
text, not only the title. Roles from alerts and Adzuna count by company name, so "Acme, Inc." from an alert and "Acme" from its
board are one company.

## Who gets the scoring slots

Each scan scores a fixed number of roles, and no single source is allowed to fill them. Preferences holds two numbers:
"Scoring slots for company boards" (default 50%) and "Scoring slots for job alerts" (default 25%). The rest, 25% by default,
is split evenly between Adzuna and web search. So a 30-role scan scores about 15 roles from Greenhouse, Lever, Ashby,
Workable and SmartRecruiters boards (your watchlist, the boards found by search, and harvested boards), 8 from your LinkedIn
and Jobright alert emails, and 7 from Adzuna and web search together.

Boards come with full descriptions, so the agent can judge them properly. Alert and Adzuna roles carry only a title, a place
and a short excerpt, and web search finds single postings, so they are the ones that would otherwise crowd the scan: they are
fresh, and they score well on what little is known. The shares apply twice: when the free ranking keeps its pool, and when
the final queue is chosen. Inside a source, the best-ranked roles win, and the one-role-per-company rule still applies. If a
source has too few roles to use its slots, they go to the other sources that have a share, biggest first. The scan readout
shows how many slots each source got. If you saved a board share of 60 earlier, set it to 50 to match.

## Adzuna: roles from boards you don't scan

Adzuna is a free job search API that gathers listings from many employers. Each scan runs the next few searches
(`adzunaCallsPerRun`, default 8; 0 turns it off): every combination of your target roles and the cities in your
locations (remote entries are skipped, because Adzuna can't filter for remote work), newest first, no older than your
"Drop postings older than" setting (30 days when it is unset, never more than 90). Like the alert emails, roles from Adzuna are dropped when they are already
saved, already on a board you scan, or fail the free filters, and the same role from two sources is scored once.

- Results carry a title, company, place, date, pay and a short excerpt, not the full description. They are scored
  from that, and the detail pane says so.
- The keys are `adzunaAppId` and `adzunaAppKey` in the `job-copilot/keys` secret. Add them by hand in the
  console (Secrets Manager, Retrieve secret value, Edit, add two rows). Without them the scan notes that Adzuna is off.
- At most 800 calls a month (`ADZUNA_MONTHLY_CALLS`), counted per month, so a free plan is never exceeded.
- Keys travel in the request URL, so no error message or log line includes the URL.

## Job-alert emails: LinkedIn and Jobright

Forward your LinkedIn job alerts (`jobalerts-noreply@linkedin.com`) and Jobright alerts (`noreply@jobright.ai`) to the
same inbound address as the rest of your mail (`inbox.htytun.com`; the Gmail steps are under "Email and the Jobs page").
No model reads these emails. `jobs/alerts.py` reads a title, company, place and pay for each role, and saves it for the next scan.

- Links are rebuilt from the job id (`linkedin.com/jobs/view/<id>/`, `jobright.ai/jobs/info/<id>`). The tracking and
  sign-in tokens in the emails' own links are never stored, and links to any other host are ignored.
- On the next scan each saved role is checked: already seen, already on a board you scan (same company, near-same title),
  or dropped by the free filters (place, title, avoid words, which is what stops other cities and remote roles).
  The rest compete in the normal ranking and are scored with the other new matches, then show on the Jobs page.
- Alert roles have no description, so they are scored from title, company and place only, and the detail pane says so.
- Roles not scored this scan wait for the next one, and are pruned after 21 days.
- The scan readout shows a line for them: how many were already on boards, dropped, or new.

## Examples: your own scored postings

The Examples tab holds postings you found yourself (on any job site) and scored 0-100 the way you would. When you
add one, the agent scores it too and the page shows both numbers side by side, plus a summary: how many land within
15 points of yours, whether it agrees on the roles you want and the ones you would pass on, and whether it orders them
like you do. Each example also says which of a scan's free filters (title, place, years, avoid words) would have dropped it
before the agent saw it, which is how you find out that a good role is being lost early. "Rescore all" scores every
example again with your current preferences, facts and prompt, so a change can be judged by whether the numbers got
closer. The posting text is kept with the example, so rescoring never needs the original page. Adding or rescoring costs
about two cents of model budget each, with a daily cap.

Your reasons are recorded as tagged points: "Good about it" and "Bad about it", one short line each (up to 8 of each),
instead of free text. The tags are what later retrieval can use directly, for instance to show the agent "roles like this
one: you liked X and disliked Y". A separate "Anything else" line holds what doesn't fit as a pro or a con.
Examples saved before this keep their single note.

## Where a scan's postings go

After a scan, "Where the N postings went" (under the scan bar) lists how many postings each free filter dropped, in this
order: wrong place, too old, title not a fit, skip-title word, already seen. For place, title and skip-title it shows the
most common dropped locations or titles, so a missing role can be traced to the filter that removed it. Titles are matched
against your target roles first; with "Also consider other software titles" on (the default), anything that looks like
software work is kept as well and ranked lower. Remote roles are dropped unless Remote is set to "remote", or it is "any"
and you list a place starting with "Remote" (like "Remote (US)"), and remote roles that name another country are dropped
either way.

## Company briefs

The brief agent is a small LangGraph graph (`backend/jobs/brief.py`):

```
plan -> research -> write -> verify
            ^  |
            +--+  one retry with broader queries when fewer than 4 sources came back
```

1. **plan** builds four Tavily queries (what they do, engineering, recent news, interview process).
2. **research** runs them and collects numbered sources (http(s) links only, deduplicated, at most 16).
   Each search is 1 credit from the same monthly budget as discovery (`TAVILY_MONTHLY_CREDITS`, 600). If the
   budget or the key is missing, the brief fails with a message instead of writing from memory.
3. **write** is one Bedrock call with a forced tool call. The model sees the numbered sources and your fact
   bank, and must cite source numbers for every company statement and fact ids for every "why you fit" point.
4. **verify** is plain code. It drops any statement that cites no source, cites a source that does not exist, or
   contains a number that is not in the cited source; any fit point whose facts do not exist or do not contain its
   numbers (the same check as the `verify_claims` MCP tool); and a summary with a figure no source supports.
   The dropped count is shown as a warning, and missing coverage (no interview-process source, a thin search,
   an empty fact bank) is listed under caveats.

A brief is made when you press Research on a role's Company brief tab, and automatically when an
application moves to `screen` or `interview` (by email, by accepting an Inbox suggestion, or by changing the
stage yourself), unless a brief under 30 days old already exists. Automatic ones send you an email when ready.
One brief is kept per company; Refresh runs it again and keeps the old content if the new run fails.
Claude can read saved briefs through the read-only `get_company_brief` MCP tool.

Cost: about 4 to 6 Tavily credits and one Bedrock call per brief. The demo profile cannot start briefs.

## Outreach: contacts and draft messages

After every scan, a worker (`OutreachFn`, `backend/jobs/outreach.py`) finds people to write to and drafts a
message for each role scoring at or above your outreach score (default 75, set under Preferences). The role
does not have to be tracked, and you can also press Draft outreach on any role, or "Draft outreach" on the Jobs page. Roles you dismissed, roles first seen more than 21 days ago and roles that
already have drafts are skipped. At most `outreachMaxPerRun` (10) roles per run, best score first.

The agent is a small LangGraph graph:

```
contacts -> write -> check -> done
              ^        |
              +- retry +   (once, with the reasons the checks gave)
```

1. **contacts** is plain code (`backend/jobs/contacts.py`, `hunter.py`). It asks Hunter Domain Search for
   people at the company (HR, IT, management, executive departments). Each is classified by plain rules on the
   job title and ranked: recruiter, then engineering manager, then senior engineering leaders, then engineers.
   Other titles are dropped. If Hunter has no key, has no one, or the monthly cap is used up, it searches public
   professional profiles with Tavily instead (names, titles and profile links, no emails). Results are cached per
   company for 30 days (7 if empty), so three roles at one company cost one lookup.
2. **write** is one Bedrock call with a forced tool call. The model sees the role, why it matched, the 12 most
   relevant facts from your fact bank, your profile card and style notes, and the people found. It writes one
   draft per person (two at most): subject, body and a LinkedIn note.
3. **check** is plain code and the model has no say in it. A draft is dropped unless it cites fact ids it was
   shown, uses only figures found in those facts or the job title, has 40 to 200 words, has no links, email
   addresses or placeholders, and does not claim you applied or attached anything. The app adds the greeting and
   your sign-off itself, so the model cannot invent a name or a closing. If every draft fails, the model gets the
   reasons and one more try. A role whose drafts keep failing is marked failed and retried on later sweeps (three
   attempts), keeping any earlier drafts.

A role's People and drafts tab shows the people found (with where each came from and an email confidence), and each draft in an
editable box with Copy email, Open in your mail app (when an email is known), Open profile and Copy note. You
mark it Contacted or Skipped. **Nothing is ever sent by the app.** The model decides nothing about who is
contacted or whether anything is sent. When a sweep that followed a scan produces drafts you get one digest email.

**Setup.** Put your Hunter key in the `hunterApiKey` field of the `job-copilot/keys` secret (Secrets Manager,
Retrieve secret value, Edit); the field already exists. Without it contacts come from web search only. Hunter's free
plan is small (about 50 credits a month, and I could not confirm it includes API access), so `hunterMonthlyCalls`
stops lookups at 40 a month. Fill in "How your messages should sound" and "Sign-off" under Preferences.

**Cost.** One Bedrock call per role (about 2,000 tokens in and 600 out, around 1.5 cents) plus one Hunter call per
new company, or 2 Tavily credits when Hunter is not used. Model spend counts toward the monthly model budget and
the worker stops when it is used up. The demo profile cannot start outreach. Claude can read prepared drafts
through the read-only `list_outreach_drafts` MCP tool.

**Privacy.** Contact details are limited to a name, job title, business email and public professional profile of
people at the company you are applying to, shown with their source. Nothing else about them is looked up or stored.

## Fact bank and the MCP server

Facts are plain CRUD in the web app, typed by you. Agents and Claude only read them.

There are two kinds. **What you have done**: experience, project, skill, achievement, education, story. These are
the only facts that can back a claim about you, so they are what company briefs, outreach drafts and `verify_claims`
use. **What you want**: goal, preference, interest (for example "my first role should have senior engineers who mentor
me" or "I prefer teams under 50 people"). The scoring agent is always shown all of these, because a want rarely shares
words with a posting and matching on the posting would hide it. A role that serves one is a plus and one that conflicts
with one is a concern, and the agent may cite it like any other fact. They are never shown to the briefs or outreach
writer, and do not count as support in `verify_claims`, since a wish is not experience.

Preferences (Preferences tab) still do the hard filtering and ranking: places, title words, years, avoid words. The
scoring agent also reads them, but they are rules; wants are the softer judgment that rules can't express.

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
4. In Gmail, add a forwarding address `jobs@inbox.htytun.com` (Settings, Forwarding and POP/IMAP). The
   confirmation code arrives in your alert email within a minute. Then add a filter that forwards job mail.
5. Add `https://jobs.htytun.com/mcp` as a custom connector in Claude, sending `mcpApiKey` as a bearer token.
6. Create your Cognito user and add it to the `owner` group.

## Notes

- Both Function URLs are public by design. The API verifies Cognito access tokens (group `owner` maps to
  your profile, `demo` to the fictional demo profile) and the MCP server verifies the bearer key, both in
  application code.
- SMS alerts are deferred. When ready: register a toll-free number, verify your phone in the SNS SMS
  sandbox, then add an SMS subscription to the alerts topic with a filter policy on `severity`.
- The budget is account-wide, not filtered to this project.

## Reading the Jobs list at a glance

Every role row is tinted by where it came from, and the same gem appears as a thin colour on the detail pane:

| Source | Gem |
| --- | --- |
| Ashby | amethyst (purple) |
| Greenhouse | emerald (green) |
| Lever | topaz (yellow) |
| LinkedIn alerts | sapphire (blue) |
| Jobright alerts | amber (orange) |
| Adzuna and web search | ruby (red); the chip on the row says which |
| Workable, SmartRecruiters | onyx (grey) |

The chips under each title show the source, a NEW mark for roles first seen in the last day and a half, the salary,
onsite or hybrid, and whether the posting welcomes new graduates or asks for experience. The ring is the fit score. The
legend above the list counts roles per source and doubles as a filter. Keys: `j` and `k` (or the arrows) move through the
list, `o` opens the posting, `t` tracks a found role. The sun/moon button in the header switches between light, dark and
following your system. The colours live in `web/src/index.css` (section 2) and the source rules in `web/src/lib/sources.ts`.
