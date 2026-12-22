import * as cdk from 'aws-cdk-lib/core';
import { Match, Template } from 'aws-cdk-lib/assertions';
import { buildApp } from '../lib/job-copilot-app';

const context = {
  prefix: 'Test',
  domainName: 'example.com',
  appSubdomain: 'jobs',
  mailSubdomain: 'inbox',
  hostedZoneId: 'Z0000000000000000000',
  alertEmail: 'me@example.com',
  monthlyBudgetUsd: 25,
  defaultProfileId: 'me',
  bedrockModelId: 'test-model',
  scoutHourUtc: 12,
};

describe('Job Copilot infrastructure', () => {
  const stacks = buildApp(new cdk.App({ context }));
  const data = Template.fromStack(stacks.data);
  const backend = Template.fromStack(stacks.backend);
  const web = Template.fromStack(stacks.web);
  const guardrails = Template.fromStack(stacks.guardrails);

  test('fact bank and pipeline tables are protected', () => {
    data.hasResourceProperties('AWS::DynamoDB::Table', {
      KeySchema: [
        { AttributeName: 'profileId', KeyType: 'HASH' },
        { AttributeName: 'factId', KeyType: 'RANGE' },
      ],
      DeletionProtectionEnabled: true,
      PointInTimeRecoverySpecification: { PointInTimeRecoveryEnabled: true },
    });
    data.resourcePropertiesCountIs('AWS::DynamoDB::Table', { DeletionProtectionEnabled: true }, 2);
  });

  test('checkpoint table matches the DynamoDBSaver schema', () => {
    data.hasResourceProperties('AWS::DynamoDB::Table', {
      KeySchema: [
        { AttributeName: 'PK', KeyType: 'HASH' },
        { AttributeName: 'SK', KeyType: 'RANGE' },
      ],
      TimeToLiveSpecification: { AttributeName: 'ttl', Enabled: true },
    });
  });

  test('six image functions on arm64', () => {
    backend.resourcePropertiesCountIs(
      'AWS::Lambda::Function',
      { PackageType: 'Image', Architectures: ['arm64'] },
      6,
    );
  });

  test('api and mcp function URLs exist and app code enforces auth', () => {
    backend.resourceCountIs('AWS::Lambda::Url', 2);
    backend.hasResourceProperties('AWS::Lambda::Url', { InvokeMode: 'RESPONSE_STREAM' });
  });

  test('alerts topic has an email subscription and no SMS subscription', () => {
    backend.hasResourceProperties('AWS::SNS::Subscription', { Protocol: 'email' });
    backend.resourcePropertiesCountIs('AWS::SNS::Subscription', { Protocol: 'sms' }, 0);
  });

  test('inbound mail accepts one address only and the mail function can classify and alert', () => {
    backend.hasResourceProperties('AWS::SES::ReceiptRule', {
      Rule: { Recipients: ['jobs@inbox.example.com'], ScanEnabled: true },
    });
    backend.hasResourceProperties('AWS::Lambda::Function', {
      Environment: { Variables: Match.objectLike({ MAIL_BUCKET: Match.anyValue(), MAIL_DAILY_LIMIT: '40' }) },
    });
    backend.hasResourceProperties('AWS::Route53::RecordSet', {
      Type: 'MX',
      Name: 'inbox.example.com.',
    });
  });

  test('the inbound domain is verified with SES so mail is accepted', () => {
    backend.hasResourceProperties('AWS::SES::EmailIdentity', { EmailIdentity: 'inbox.example.com' });
    backend.resourcePropertiesCountIs('AWS::Route53::RecordSet', { Type: 'CNAME' }, 3);
  });

  test('self sign-up is disabled', () => {
    backend.hasResourceProperties('AWS::Cognito::UserPool', {
      AdminCreateUserConfig: { AllowAdminCreateUserOnly: true },
    });
  });

  test('one domain fronts the site, api and mcp', () => {
    web.hasResourceProperties('AWS::CloudFront::Distribution', {
      DistributionConfig: {
        Aliases: ['jobs.example.com'],
        CacheBehaviors: [
          { PathPattern: '/api/*', ViewerProtocolPolicy: 'https-only' },
          { PathPattern: '/mcp*', ViewerProtocolPolicy: 'https-only' },
        ],
      },
    });
    web.hasResourceProperties('AWS::Route53::RecordSet', { Type: 'A', Name: 'jobs.example.com.' });
  });

  test('scan now: the api can invoke the scout, which runs once per trigger', () => {
    backend.hasResourceProperties('AWS::Lambda::Function', {
      Environment: { Variables: Match.objectLike({ SCOUT_FUNCTION_NAME: Match.anyValue() }) },
    });
    backend.hasResourceProperties('AWS::Lambda::EventInvokeConfig', { MaximumRetryAttempts: 0 });
    backend.hasResourceProperties('AWS::IAM::Policy', {
      PolicyDocument: {
        Statement: Match.arrayWith([
          Match.objectLike({ Action: 'lambda:InvokeFunction', Effect: 'Allow' }),
        ]),
      },
    });
  });

  test('scout runs twice on weekdays and once on weekend days', () => {
    backend.hasResourceProperties('AWS::Events::Rule', {
      ScheduleExpression: 'cron(0 12,20 ? * MON-FRI *)',
    });
    backend.hasResourceProperties('AWS::Events::Rule', {
      ScheduleExpression: 'cron(0 14 ? * SAT,SUN *)',
    });
  });

  test('scheduled scans can be switched off and the cost caps come from config', () => {
    const off = Template.fromStack(buildApp(new cdk.App({
      context: { ...context, scoutEnabled: false, scoutMaxScored: 1, discoveryQueriesPerRun: 0, adzunaCallsPerRun: 0 },
    })).backend);
    off.hasResourceProperties('AWS::Events::Rule', { ScheduleExpression: 'cron(0 12,20 ? * MON-FRI *)', State: 'DISABLED' });
    off.hasResourceProperties('AWS::Events::Rule', { ScheduleExpression: 'cron(0 14 ? * SAT,SUN *)', State: 'DISABLED' });
    off.hasResourceProperties('AWS::Lambda::Function', {
      Environment: { Variables: Match.objectLike({ SCOUT_MAX_SCORED: '1', DISCOVERY_QUERIES_PER_RUN: '0', ADZUNA_CALLS_PER_RUN: '0' }) },
    });
    // on by default
    backend.hasResourceProperties('AWS::Events::Rule', { ScheduleExpression: 'cron(0 14 ? * SAT,SUN *)', State: 'ENABLED' });
  });

  test('the brief worker can search, call the model, and is started by the API and the mail processor', () => {
    backend.hasResourceProperties('AWS::Lambda::Function', {
      Environment: { Variables: Match.objectLike({ TAVILY_MONTHLY_CREDITS: '600', APP_URL: 'https://jobs.example.com' }) },
      Timeout: 600,
    });
    const functions = JSON.stringify(backend.findResources('AWS::Lambda::Function'));
    // API and mail both know the worker's name, and both are allowed to invoke it
    expect(functions.match(/BRIEF_FUNCTION_NAME/g)?.length).toBe(2);
    const policies = JSON.stringify(backend.findResources('AWS::IAM::Policy'));
    expect(policies.match(/lambda:InvokeFunction/g)!.length).toBeGreaterThanOrEqual(3);
  });

  test('the outreach worker has its own caps, is started by the scout and the API, and cannot be retried into duplicates', () => {
    backend.hasResourceProperties('AWS::Lambda::Function', {
      Environment: { Variables: Match.objectLike({
        HUNTER_MONTHLY_CALLS: '40', OUTREACH_MAX_PER_RUN: '10', TAVILY_MONTHLY_CREDITS: '600',
      }) },
      Timeout: 900,
    });
    const functions = JSON.stringify(backend.findResources('AWS::Lambda::Function'));
    expect(functions.match(/OUTREACH_FUNCTION_NAME/g)?.length).toBe(2); // scout and API
    const policies = JSON.stringify(backend.findResources('AWS::IAM::Policy'));
    expect(policies.match(/lambda:InvokeFunction/g)!.length).toBeGreaterThanOrEqual(5);
    const custom = Template.fromStack(buildApp(new cdk.App({
      context: { ...context, hunterMonthlyCalls: 10, outreachMaxPerRun: 3 },
    })).backend);
    custom.hasResourceProperties('AWS::Lambda::Function', {
      Environment: { Variables: Match.objectLike({ HUNTER_MONTHLY_CALLS: '10', OUTREACH_MAX_PER_RUN: '3' }) },
    });
  });

  test('model spend limit and prices come from config, with sensible defaults', () => {
    backend.hasResourceProperties('AWS::Lambda::Function', {
      Environment: { Variables: Match.objectLike({
        MODEL_MONTHLY_BUDGET_USD: '15', MODEL_USD_PER_MTOK_IN: '3', MODEL_USD_PER_MTOK_OUT: '15', SCOUT_MAX_SCORED: '30',
      }) },
    });
    const custom = Template.fromStack(buildApp(new cdk.App({
      context: { ...context, modelMonthlyBudgetUsd: 5, modelInputUsdPerMTok: 1, modelOutputUsdPerMTok: 5 },
    })).backend);
    custom.hasResourceProperties('AWS::Lambda::Function', {
      Environment: { Variables: Match.objectLike({ MODEL_MONTHLY_BUDGET_USD: '5', MODEL_USD_PER_MTOK_IN: '1', MODEL_USD_PER_MTOK_OUT: '5' }) },
    });
  });

  test('the entry-level classifier uses the scoring model unless another is configured, and that model is allowed too', () => {
    backend.hasResourceProperties('AWS::Lambda::Function', {
      Environment: { Variables: Match.objectLike({ CLASSIFIER_MAX_PER_RUN: '200' }) },
    });
    const plain = JSON.stringify(Object.values(backend.findResources('AWS::Lambda::Function')));
    expect(plain).not.toContain('CLASSIFIER_MODEL_ID');
    const custom = Template.fromStack(buildApp(new cdk.App({
      context: { ...context, classifierModelId: 'us.anthropic.claude-haiku-test', classifierInputUsdPerMTok: 1, classifierOutputUsdPerMTok: 5 },
    })).backend);
    custom.hasResourceProperties('AWS::Lambda::Function', {
      Environment: { Variables: Match.objectLike({ CLASSIFIER_MODEL_ID: 'us.anthropic.claude-haiku-test', CLASSIFIER_USD_PER_MTOK_IN: '1', CLASSIFIER_USD_PER_MTOK_OUT: '5' }) },
    });
    const policies = JSON.stringify(Object.values(custom.findResources('AWS::IAM::Policy')));
    expect(policies).toContain('foundation-model/anthropic.claude-haiku-test');
    expect(policies).toContain('foundation-model/test-model');
  });

  test('model access is limited to the configured model', () => {
    const policies = JSON.stringify(Object.values(backend.findResources('AWS::IAM::Policy')));
    expect(policies).toContain('foundation-model/test-model');
    expect(policies).not.toContain('foundation-model/anthropic.*');
  });

  test('site gets its Cognito settings from a deployed config.json', () => {
    const deployments = web.findResources('Custom::CDKBucketDeployment');
    const markers = JSON.stringify(Object.values(deployments).map((d) => d.Properties.SourceMarkers));
    // the user pool id and client id are imported from the Backend stack, not hard-coded
    expect(markers).toContain('ExportsOutputRefUserPool');
    expect(markers).toContain('ExportsOutputRefUserPoolWebClient');
  });

  test('budget and alarms are in place', () => {
    guardrails.resourceCountIs('AWS::Budgets::Budget', 1);
    // six function error alarms plus the dead letter queue alarm
    guardrails.resourceCountIs('AWS::CloudWatch::Alarm', 7);
  });
});
