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

  test('five image functions on arm64', () => {
    backend.resourcePropertiesCountIs(
      'AWS::Lambda::Function',
      { PackageType: 'Image', Architectures: ['arm64'] },
      5,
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

  test('inbound mail rule and MX record', () => {
    backend.hasResourceProperties('AWS::SES::ReceiptRule', {
      Rule: { Recipients: ['inbox.example.com'], ScanEnabled: true },
    });
    backend.hasResourceProperties('AWS::Route53::RecordSet', {
      Type: 'MX',
      Name: 'inbox.example.com.',
    });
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
    // five function error alarms plus the dead letter queue alarm
    guardrails.resourceCountIs('AWS::CloudWatch::Alarm', 6);
  });
});
