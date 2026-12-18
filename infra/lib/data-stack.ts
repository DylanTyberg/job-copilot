import * as cdk from 'aws-cdk-lib/core';
import { Construct } from 'constructs';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';

/**
 * Stateful resources. Everything here is retained if the stack is deleted.
 * Every table is keyed by profileId so the real profile and the fictional
 * demo candidate can live side by side.
 */
export class DataStack extends cdk.Stack {
  readonly facts: dynamodb.Table;
  readonly pipeline: dynamodb.Table;
  readonly postings: dynamodb.Table;
  readonly checkpoints: dynamodb.Table;
  readonly documents: s3.Bucket;
  readonly secret: secretsmanager.Secret;

  constructor(scope: Construct, id: string, props?: cdk.StackProps) {
    super(scope, id, props);

    const profileKey = { name: 'profileId', type: dynamodb.AttributeType.STRING };
    const tableDefaults = {
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      removalPolicy: cdk.RemovalPolicy.RETAIN,
    };

    // The fact bank: verified claims about you. Sort key is the fact id.
    this.facts = new dynamodb.Table(this, 'Facts', {
      ...tableDefaults,
      partitionKey: profileKey,
      sortKey: { name: 'factId', type: dynamodb.AttributeType.STRING },
      pointInTimeRecoverySpecification: { pointInTimeRecoveryEnabled: true },
      deletionProtection: true,
    });

    // Single table for applications, contacts, drafts, briefs and per-profile config.
    // sk examples: APP#<id>, CONTACT#<id>, DRAFT#<id>, BRIEF#<id>, CONFIG
    // stageKey = "<stage>#<updatedAt>" so a begins_with query returns one stage in time order.
    this.pipeline = new dynamodb.Table(this, 'Pipeline', {
      ...tableDefaults,
      partitionKey: profileKey,
      sortKey: { name: 'sk', type: dynamodb.AttributeType.STRING },
      pointInTimeRecoverySpecification: { pointInTimeRecoveryEnabled: true },
      deletionProtection: true,
    });
    this.pipeline.addGlobalSecondaryIndex({
      indexName: 'byStage',
      partitionKey: profileKey,
      sortKey: { name: 'stageKey', type: dynamodb.AttributeType.STRING },
      projectionType: dynamodb.ProjectionType.ALL,
    });

    // Every posting the scout has seen, with its score. Expires on its own.
    this.postings = new dynamodb.Table(this, 'Postings', {
      ...tableDefaults,
      partitionKey: profileKey,
      sortKey: { name: 'postingKey', type: dynamodb.AttributeType.STRING }, // source#board#jobId
      timeToLiveAttribute: 'ttl',
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });
    this.postings.addGlobalSecondaryIndex({
      indexName: 'byScore',
      partitionKey: profileKey,
      sortKey: { name: 'score', type: dynamodb.AttributeType.NUMBER },
      projectionType: dynamodb.ProjectionType.ALL,
    });

    // LangGraph DynamoDBSaver table. Key schema and TTL attribute taken from
    // AWS's documented CloudFormation template (PK/SK strings, ttl).
    this.checkpoints = new dynamodb.Table(this, 'Checkpoints', {
      ...tableDefaults,
      partitionKey: { name: 'PK', type: dynamodb.AttributeType.STRING },
      sortKey: { name: 'SK', type: dynamodb.AttributeType.STRING },
      timeToLiveAttribute: 'ttl',
      pointInTimeRecoverySpecification: { pointInTimeRecoveryEnabled: true },
    });

    // Resumes, generated documents and large checkpoint payloads.
    this.documents = new s3.Bucket(this, 'Documents', {
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      enforceSSL: true,
      versioned: true,
      removalPolicy: cdk.RemovalPolicy.RETAIN,
      lifecycleRules: [
        { prefix: 'checkpoints/', expiration: cdk.Duration.days(14) },
        { noncurrentVersionExpiration: cdk.Duration.days(90) },
      ],
    });

    // One JSON secret. The MCP API key is generated here; fill the rest in by hand.
    // generateSecretString only runs on creation, so later deploys never overwrite your values.
    this.secret = new secretsmanager.Secret(this, 'Keys', {
      secretName: 'job-copilot/keys',
      description: 'API keys for Job Copilot: MCP key (generated), Hunter, search, Langfuse',
      generateSecretString: {
        secretStringTemplate: JSON.stringify({
          hunterApiKey: '',
          searchApiKey: '',
          langfusePublicKey: '',
          langfuseSecretKey: '',
        }),
        generateStringKey: 'mcpApiKey',
        passwordLength: 40,
        excludePunctuation: true,
      },
      removalPolicy: cdk.RemovalPolicy.RETAIN,
    });

    new cdk.CfnOutput(this, 'FactsTableName', {
      value: this.facts.tableName,
      description: 'Pass to backend/scripts/seed_facts.py --table',
    });
    new cdk.CfnOutput(this, 'PipelineTableName', {
      value: this.pipeline.tableName,
      description: 'Pass to backend/scripts/seed_preferences.py --table',
    });
  }
}
