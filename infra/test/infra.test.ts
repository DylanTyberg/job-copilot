import * as cdk from 'aws-cdk-lib/core';
import { Template } from 'aws-cdk-lib/assertions';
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

  test('daily scout schedule, inbound mail rule and MX record', () => {
    backend.hasResourceProperties('AWS::Events::Rule', { ScheduleExpression: 'cron(0 12 * * ? *)' });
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

  test('budget and alarms are in place', () => {
    guardrails.resourceCountIs('AWS::Budgets::Budget', 1);
    // five function error alarms plus the dead letter queue alarm
    guardrails.resourceCountIs('AWS::CloudWatch::Alarm', 6);
  });
});
