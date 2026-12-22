import * as cdk from 'aws-cdk-lib/core';
import { Construct } from 'constructs';
import * as path from 'node:path';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as destinations from 'aws-cdk-lib/aws-lambda-destinations';
import * as ecrAssets from 'aws-cdk-lib/aws-ecr-assets';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as s3n from 'aws-cdk-lib/aws-s3-notifications';
import * as sns from 'aws-cdk-lib/aws-sns';
import * as subs from 'aws-cdk-lib/aws-sns-subscriptions';
import * as sqs from 'aws-cdk-lib/aws-sqs';
import * as events from 'aws-cdk-lib/aws-events';
import * as targets from 'aws-cdk-lib/aws-events-targets';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import * as ses from 'aws-cdk-lib/aws-ses';
import * as sesActions from 'aws-cdk-lib/aws-ses-actions';
import * as route53 from 'aws-cdk-lib/aws-route53';
import { AppConfig } from './config';
import { DataStack } from './data-stack';

export interface BackendStackProps extends cdk.StackProps {
  readonly config: AppConfig;
  readonly data: DataStack;
}

const BACKEND_DIR = path.join(__dirname, '..', '..', 'backend');

export class BackendStack extends cdk.Stack {
  readonly apiUrl: lambda.FunctionUrl;
  readonly mcpUrl: lambda.FunctionUrl;
  /** Browser-safe Cognito settings, written to /config.json by the Web stack. */
  readonly cognito: { userPoolId: string; clientId: string; domain: string };
  readonly alertsTopic: sns.Topic;
  readonly dlq: sqs.Queue;
  readonly monitoredFunctions: { name: string; fn: lambda.IFunction }[];

  constructor(scope: Construct, id: string, props: BackendStackProps) {
    super(scope, id, props);
    const { config, data } = props;

    // ---------------------------------------------------------------- alerts
    // Email now. An SMS subscription can be added later with a filter policy on `severity`.
    this.alertsTopic = new sns.Topic(this, 'AlertsTopic', { displayName: 'Job Copilot alerts' });
    this.alertsTopic.addSubscription(new subs.EmailSubscription(config.alertEmail));

    this.dlq = new sqs.Queue(this, 'FailedWorkQueue', {
      retentionPeriod: cdk.Duration.days(14),
      enforceSSL: true,
    });

    // ----------------------------------------------------------- inbound mail
    // Transient raw emails. Expire after 30 days and delete with the stack.
    const mailBucket = new s3.Bucket(this, 'MailBucket', {
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      enforceSSL: true,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
      autoDeleteObjects: true,
      lifecycleRules: [{ expiration: cdk.Duration.days(30) }],
    });

    // ------------------------------------------------------------------ auth
    const userPool = new cognito.UserPool(this, 'UserPool', {
      userPoolName: 'job-copilot',
      selfSignUpEnabled: false,
      signInAliases: { email: true },
      accountRecovery: cognito.AccountRecovery.EMAIL_ONLY,
      mfa: cognito.Mfa.OPTIONAL,
      mfaSecondFactor: { otp: true, sms: false },
      removalPolicy: cdk.RemovalPolicy.RETAIN,
    });
    for (const groupName of ['owner', 'demo']) {
      new cognito.CfnUserPoolGroup(this, `Group-${groupName}`, {
        userPoolId: userPool.userPoolId,
        groupName,
      });
    }
    const userPoolClient = userPool.addClient('WebClient', {
      generateSecret: false,
      authFlows: { userSrp: true },
      oAuth: {
        flows: { authorizationCodeGrant: true },
        scopes: [cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL, cognito.OAuthScope.PROFILE],
        callbackUrls: [`https://${config.appDomain}/auth/callback`, 'http://localhost:5173/auth/callback'],
        logoutUrls: [`https://${config.appDomain}/`, 'http://localhost:5173/'],
      },
    });
    const cognitoDomainPrefix = 'job-copilot-' + config.domainName.split('.')[0];
    userPool.addDomain('HostedUiDomain', { cognitoDomain: { domainPrefix: cognitoDomainPrefix } });
    this.cognito = {
      userPoolId: userPool.userPoolId,
      clientId: userPoolClient.userPoolClientId,
      domain: `${cognitoDomainPrefix}.auth.${this.region}.amazoncognito.com`,
    };

    // ------------------------------------------------------------- functions
    const logGroup = (name: string) =>
      new logs.LogGroup(this, `${name}Logs`, {
        retention: logs.RetentionDays.TWO_WEEKS,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      });

    const webImage = (cmd?: string[]) =>
      lambda.DockerImageCode.fromImageAsset(BACKEND_DIR, {
        file: 'Dockerfile.web',
        platform: ecrAssets.Platform.LINUX_ARM64,
        cmd,
      });
    const jobsImage = (handler: string) =>
      lambda.DockerImageCode.fromImageAsset(BACKEND_DIR, {
        file: 'Dockerfile.jobs',
        platform: ecrAssets.Platform.LINUX_ARM64,
        cmd: [handler],
      });

    const baseEnv: Record<string, string> = {
      PROFILE_DEFAULT: config.defaultProfileId,
      FACTS_TABLE: data.facts.tableName,
      PIPELINE_TABLE: data.pipeline.tableName,
      POSTINGS_TABLE: data.postings.tableName,
      DOCUMENTS_BUCKET: data.documents.bucketName,
      SECRET_ARN: data.secret.secretArn,
      ALERTS_TOPIC_ARN: this.alertsTopic.topicArn,
      BEDROCK_MODEL_ID: config.bedrockModelId,
      // Model spend is counted from token usage; the scout stops scoring when the month's budget is used.
      MODEL_MONTHLY_BUDGET_USD: String(config.modelMonthlyBudgetUsd),
      MODEL_USD_PER_MTOK_IN: String(config.modelInputUsdPerMTok),
      MODEL_USD_PER_MTOK_OUT: String(config.modelOutputUsdPerMTok),
    };

    const fnDefaults = {
      architecture: lambda.Architecture.ARM_64,
      memorySize: 1024,
    };

    // Scans and briefs share one monthly Tavily credit budget (the free plan has 1,000 credits a month).
    const tavilyMonthlyCredits = '600';

    // The brief worker is defined first because the API and mail processor invoke it.
    const briefFn = new lambda.DockerImageFunction(this, 'BriefFn', {
      ...fnDefaults,
      code: jobsImage('jobs.handlers.brief'),
      timeout: cdk.Duration.minutes(10),
      logGroup: logGroup('BriefFn'),
      environment: {
        ...baseEnv,
        APP_URL: `https://${config.appDomain}`,
        TAVILY_MONTHLY_CREDITS: tavilyMonthlyCredits, // a brief makes 4 to 6 searches, 1 credit each
      },
      retryAttempts: 1,
      onFailure: new destinations.SqsDestination(this.dlq),
    });

    // The outreach worker finds contacts and drafts messages for high-scoring roles. The scout starts it
    // after each scan and the API starts it from the Jobs page, so it is defined first.
    const outreachFn = new lambda.DockerImageFunction(this, 'OutreachFn', {
      ...fnDefaults,
      code: jobsImage('jobs.handlers.outreach'),
      timeout: cdk.Duration.minutes(15),
      logGroup: logGroup('OutreachFn'),
      environment: {
        ...baseEnv,
        APP_URL: `https://${config.appDomain}`,
        TAVILY_MONTHLY_CREDITS: tavilyMonthlyCredits, // profile lookups when Hunter has nothing, 2 credits per company
        HUNTER_MONTHLY_CALLS: String(config.hunterMonthlyCalls), // Hunter lookups per month, one per new company
        OUTREACH_MAX_PER_RUN: String(config.outreachMaxPerRun), // roles drafted per run
      },
      // Records stay "running" for 20 minutes and the next scan or the Draft button picks up anything missed.
      retryAttempts: 0,
      onFailure: new destinations.SqsDestination(this.dlq),
    });

    // The scout is defined early because the API starts it on demand (Scan now).
    const scoutFn = new lambda.DockerImageFunction(this, 'ScoutFn', {
      ...fnDefaults,
      code: jobsImage('jobs.handlers.scout'),
      timeout: cdk.Duration.minutes(15),
      logGroup: logGroup('ScoutFn'),
      environment: {
        ...baseEnv,
        APP_URL: `https://${config.appDomain}`,
        ALERT_SCORE: '80', // roles at or above this score are included in the alert email
        SCOUT_MAX_SCORED: String(config.scoutMaxScored), // cap on model calls per scan
        DISCOVERY_QUERIES_PER_RUN: String(config.discoveryQueriesPerRun), // Tavily searches per scan, 1 credit each
        TAVILY_MONTHLY_CREDITS: tavilyMonthlyCredits, // discovery stops at this many credits a month
        ADZUNA_CALLS_PER_RUN: String(config.adzunaCallsPerRun), // Adzuna searches per scan; keys come from the secret
        CLASSIFIER_MAX_PER_RUN: String(config.classifierMaxPerRun), // roles sent to the entry-level classifier per scan
        // The classifier defaults to the scoring model and its prices; these are set only when you choose another model.
        ...(config.classifierModelId ? { CLASSIFIER_MODEL_ID: config.classifierModelId } : {}),
        ...(config.classifierInputUsdPerMTok > 0 ? { CLASSIFIER_USD_PER_MTOK_IN: String(config.classifierInputUsdPerMTok) } : {}),
        ...(config.classifierOutputUsdPerMTok > 0 ? { CLASSIFIER_USD_PER_MTOK_OUT: String(config.classifierOutputUsdPerMTok) } : {}),
        OUTREACH_FUNCTION_NAME: outreachFn.functionName, // started after a scan to draft outreach
      },
      // A rerun would re-read every board for nothing; the next scan retries anything that failed.
      retryAttempts: 0,
      onFailure: new destinations.SqsDestination(this.dlq),
    });

    const apiFn = new lambda.DockerImageFunction(this, 'ApiFn', {
      ...fnDefaults,
      code: webImage(),
      timeout: cdk.Duration.minutes(2),
      logGroup: logGroup('ApiFn'),
      reservedConcurrentExecutions: config.apiReservedConcurrency,
      environment: {
        ...baseEnv,
        CHECKPOINTS_TABLE: data.checkpoints.tableName,
        BRIEF_FUNCTION_NAME: briefFn.functionName,
        OUTREACH_FUNCTION_NAME: outreachFn.functionName,
        SCOUT_FUNCTION_NAME: scoutFn.functionName,
        COGNITO_USER_POOL_ID: userPool.userPoolId,
        COGNITO_CLIENT_ID: userPoolClient.userPoolClientId,
        AWS_LWA_INVOKE_MODE: 'response_stream',
        AWS_LWA_READINESS_CHECK_PATH: '/health',
      },
    });

    const mcpFn = new lambda.DockerImageFunction(this, 'McpFn', {
      ...fnDefaults,
      code: webImage(['python', '-m', 'uvicorn', 'app.mcp_server:app', '--host', '0.0.0.0', '--port', '8080']),
      timeout: cdk.Duration.minutes(1),
      logGroup: logGroup('McpFn'),
      reservedConcurrentExecutions: config.mcpReservedConcurrency,
      environment: {
        ...baseEnv,
        AWS_LWA_INVOKE_MODE: 'buffered',
        AWS_LWA_READINESS_CHECK_PATH: '/health',
      },
    });

    const mailFn = new lambda.DockerImageFunction(this, 'MailFn', {
      ...fnDefaults,
      code: jobsImage('jobs.handlers.mail'),
      timeout: cdk.Duration.minutes(2),
      logGroup: logGroup('MailFn'),
      environment: {
        ...baseEnv,
        MAIL_BUCKET: mailBucket.bucketName,
        BRIEF_FUNCTION_NAME: briefFn.functionName,
        APP_URL: `https://${config.appDomain}`,
        MAIL_DAILY_LIMIT: '40', // model calls per day, a cap on cost if the address ever gets spammed
      },
      retryAttempts: 1,
      onFailure: new destinations.SqsDestination(this.dlq),
    });

    // Function URLs. Both are public by design; the app code enforces auth:
    //   api: Cognito JWT in the Authorization header
    //   mcp: bearer API key from the secret
    this.apiUrl = apiFn.addFunctionUrl({
      authType: lambda.FunctionUrlAuthType.NONE,
      invokeMode: lambda.InvokeMode.RESPONSE_STREAM,
    });
    this.mcpUrl = mcpFn.addFunctionUrl({ authType: lambda.FunctionUrlAuthType.NONE });

    // -------------------------------------------------------------- triggers
    // Twice on weekdays (scoutHourUtc and eight hours later), once on weekend days.
    // With scoutHourUtc = 12 that is about 7am and 3pm US Eastern on weekdays, and 9am on weekends.
    const scoutTarget = () =>
      new targets.LambdaFunction(scoutFn, { deadLetterQueue: this.dlq, retryAttempts: 2 });
    const firstRun = config.scoutHourUtc;
    new events.Rule(this, 'ScoutWeekdays', {
      description: 'Role scout, twice on weekdays',
      enabled: config.scoutEnabled,
      schedule: events.Schedule.cron({
        minute: '0',
        hour: `${firstRun},${(firstRun + 8) % 24}`,
        weekDay: 'MON-FRI',
      }),
      targets: [scoutTarget()],
    });
    new events.Rule(this, 'ScoutWeekends', {
      description: 'Role scout, once on weekend days',
      enabled: config.scoutEnabled,
      schedule: events.Schedule.cron({ minute: '0', hour: String((firstRun + 2) % 24), weekDay: 'SAT,SUN' }),
      targets: [scoutTarget()],
    });

    mailBucket.addEventNotification(
      s3.EventType.OBJECT_CREATED,
      new s3n.LambdaDestination(mailFn),
      { prefix: 'mail/' },
    );

    // ------------------------------------------------------------ inbound SES
    const zone = route53.HostedZone.fromHostedZoneAttributes(this, 'Zone', {
      hostedZoneId: config.hostedZoneId,
      zoneName: config.domainName,
    });
    // Receiving mail needs the MX record, a receipt rule, and a verified domain: without the verified domain SES
    // refuses every message with "550 5.1.1 mailbox unavailable" before the rule is looked at. Easy DKIM verifies it
    // through three CNAME records, which this stack publishes itself.
    const inboxIdentity = new ses.EmailIdentity(this, 'InboxIdentity', {
      identity: ses.Identity.domain(config.mailDomain),
    });
    [
      [inboxIdentity.dkimDnsTokenName1, inboxIdentity.dkimDnsTokenValue1],
      [inboxIdentity.dkimDnsTokenName2, inboxIdentity.dkimDnsTokenValue2],
      [inboxIdentity.dkimDnsTokenName3, inboxIdentity.dkimDnsTokenValue3],
    ].forEach(([name, value], i) => {
      new route53.CnameRecord(this, `InboxDkim${i + 1}`, { zone, recordName: `${name}.`, domainName: value });
    });
    new route53.MxRecord(this, 'InboxMx', {
      zone,
      recordName: config.mailDomain,
      values: [{ priority: 10, hostName: `inbound-smtp.${this.region}.amazonaws.com` }],
    });
    const ruleSetName = 'job-copilot-inbound';
    new ses.ReceiptRuleSet(this, 'InboundRules', {
      receiptRuleSetName: ruleSetName,
      rules: [
        {
          receiptRuleName: 'store-to-s3',
          // Only the one address. Anything else sent to the subdomain is rejected by SES, so it costs nothing.
          recipients: [`jobs@${config.mailDomain}`],
          scanEnabled: true,
          actions: [new sesActions.S3({ bucket: mailBucket, objectKeyPrefix: 'mail/' })],
        },
      ],
    });

    // ------------------------------------------------------------------- IAM
    // Allow only the configured model. A cross-region inference profile id like
    // "us.anthropic.claude-sonnet-5" needs the underlying model in every region it can route to.
    const stripRegion = (id: string): string => id.replace(/^(us|eu|apac|global|us-gov)\./, '');
    const modelIds = [config.bedrockModelId, ...(config.classifierModelId ? [config.classifierModelId] : [])].map(stripRegion);
    const bedrock = new iam.PolicyStatement({
      actions: ['bedrock:InvokeModel', 'bedrock:InvokeModelWithResponseStream'],
      resources: modelIds.flatMap((baseModelId) => [
        `arn:aws:bedrock:*::foundation-model/${baseModelId}`,
        `arn:aws:bedrock:*:${this.account}:inference-profile/*${baseModelId}`,
      ]),
    });

    // api: the interactive agent
    data.facts.grantReadWriteData(apiFn);
    data.pipeline.grantReadWriteData(apiFn);
    data.postings.grantReadWriteData(apiFn);
    data.checkpoints.grantReadWriteData(apiFn);
    data.documents.grantReadWrite(apiFn);
    data.secret.grantRead(apiFn);
    this.alertsTopic.grantPublish(apiFn);
    briefFn.grantInvoke(apiFn);
    outreachFn.grantInvoke(apiFn);
    scoutFn.grantInvoke(apiFn);
    apiFn.addToRolePolicy(bedrock);

    // mcp: the tool surface (no model access)
    data.facts.grantReadWriteData(mcpFn);
    data.pipeline.grantReadWriteData(mcpFn);
    data.postings.grantReadWriteData(mcpFn);
    data.documents.grantReadWrite(mcpFn);
    data.secret.grantRead(mcpFn);
    this.alertsTopic.grantPublish(mcpFn);

    // scout: reads facts and preferences, writes postings and its scan status
    data.facts.grantReadData(scoutFn);
    data.pipeline.grantReadWriteData(scoutFn);
    data.postings.grantReadWriteData(scoutFn);
    data.secret.grantRead(scoutFn);
    this.alertsTopic.grantPublish(scoutFn);
    scoutFn.addToRolePolicy(bedrock);
    outreachFn.grantInvoke(scoutFn);

    // outreach: reads postings, facts and briefs; writes contacts and drafts; calls Hunter, Tavily and the model
    data.facts.grantReadData(outreachFn);
    data.pipeline.grantReadWriteData(outreachFn);
    data.postings.grantReadData(outreachFn);
    data.secret.grantRead(outreachFn);
    this.alertsTopic.grantPublish(outreachFn);
    outreachFn.addToRolePolicy(bedrock);

    // mail: reads raw email, updates pipeline, triggers briefs
    mailBucket.grantRead(mailFn);
    data.pipeline.grantReadWriteData(mailFn);
    this.alertsTopic.grantPublish(mailFn);
    briefFn.grantInvoke(mailFn);
    mailFn.addToRolePolicy(bedrock);

    // brief: researches a company and writes the prep brief
    data.facts.grantReadData(briefFn);
    data.pipeline.grantReadWriteData(briefFn);
    data.documents.grantReadWrite(briefFn);
    data.secret.grantRead(briefFn);
    this.alertsTopic.grantPublish(briefFn);
    briefFn.addToRolePolicy(bedrock);

    this.monitoredFunctions = [
      { name: 'Api', fn: apiFn },
      { name: 'Mcp', fn: mcpFn },
      { name: 'Scout', fn: scoutFn },
      { name: 'Mail', fn: mailFn },
      { name: 'Brief', fn: briefFn },
      { name: 'Outreach', fn: outreachFn },
    ];

    // --------------------------------------------------------------- outputs
    new cdk.CfnOutput(this, 'UserPoolId', { value: userPool.userPoolId });
    new cdk.CfnOutput(this, 'UserPoolClientId', { value: userPoolClient.userPoolClientId });
    new cdk.CfnOutput(this, 'CognitoDomain', {
      value: `${cognitoDomainPrefix}.auth.${this.region}.amazoncognito.com`,
    });
    new cdk.CfnOutput(this, 'InboundAddress', { value: `jobs@${config.mailDomain}` });
    new cdk.CfnOutput(this, 'ReceiptRuleSetName', {
      value: ruleSetName,
      description: `Activate once: aws ses set-active-receipt-rule-set --rule-set-name ${ruleSetName}`,
    });
  }
}
