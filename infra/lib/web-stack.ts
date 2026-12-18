import * as cdk from 'aws-cdk-lib/core';
import { Construct } from 'constructs';
import * as fs from 'node:fs';
import * as path from 'node:path';
import * as acm from 'aws-cdk-lib/aws-certificatemanager';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as route53 from 'aws-cdk-lib/aws-route53';
import * as route53Targets from 'aws-cdk-lib/aws-route53-targets';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as s3deploy from 'aws-cdk-lib/aws-s3-deployment';
import { AppConfig } from './config';

export interface WebStackProps extends cdk.StackProps {
  readonly config: AppConfig;
  readonly apiUrl: lambda.FunctionUrl;
  readonly mcpUrl: lambda.FunctionUrl;
  readonly cognito: { userPoolId: string; clientId: string; domain: string };
}

/**
 * One domain for everything:
 *   /          React app (S3)
 *   /api/*     agent API (Lambda Function URL, streaming)
 *   /mcp       MCP server (Lambda Function URL), the URL you give Claude as a custom connector
 */
export class WebStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props: WebStackProps) {
    super(scope, id, props);
    const { config } = props;

    const zone = route53.HostedZone.fromHostedZoneAttributes(this, 'Zone', {
      hostedZoneId: config.hostedZoneId,
      zoneName: config.domainName,
    });

    // CloudFront certificates must live in us-east-1, which is where this stack deploys.
    const certificate = new acm.Certificate(this, 'Certificate', {
      domainName: config.appDomain,
      validation: acm.CertificateValidation.fromDns(zone),
    });

    const siteBucket = new s3.Bucket(this, 'SiteBucket', {
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      enforceSSL: true,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
      autoDeleteObjects: true,
    });

    // SPA routing: rewrite extensionless paths to index.html on the default behavior only.
    // (Distribution-level error pages would also rewrite real 403/404 API responses.)
    const spaRewrite = new cloudfront.Function(this, 'SpaRewrite', {
      runtime: cloudfront.FunctionRuntime.JS_2_0,
      code: cloudfront.FunctionCode.fromInline(`
function handler(event) {
  var request = event.request;
  if (request.uri.indexOf('.') === -1) {
    request.uri = '/index.html';
  }
  return request;
}`),
    });

    const lambdaBehavior = (url: lambda.FunctionUrl): cloudfront.BehaviorOptions => ({
      origin: new origins.FunctionUrlOrigin(url, { readTimeout: cdk.Duration.seconds(60) }),
      viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.HTTPS_ONLY,
      allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
      cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
      originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
    });

    const distribution = new cloudfront.Distribution(this, 'Distribution', {
      domainNames: [config.appDomain],
      certificate,
      defaultRootObject: 'index.html',
      minimumProtocolVersion: cloudfront.SecurityPolicyProtocol.TLS_V1_2_2021,
      httpVersion: cloudfront.HttpVersion.HTTP2_AND_3,
      priceClass: cloudfront.PriceClass.PRICE_CLASS_100,
      defaultBehavior: {
        origin: origins.S3BucketOrigin.withOriginAccessControl(siteBucket),
        viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
        cachePolicy: cloudfront.CachePolicy.CACHING_OPTIMIZED,
        functionAssociations: [
          { function: spaRewrite, eventType: cloudfront.FunctionEventType.VIEWER_REQUEST },
        ],
      },
      additionalBehaviors: {
        '/api/*': lambdaBehavior(props.apiUrl),
        '/mcp*': lambdaBehavior(props.mcpUrl),
      },
    });

    const recordName = config.appDomain;
    const target = route53.RecordTarget.fromAlias(new route53Targets.CloudFrontTarget(distribution));
    new route53.ARecord(this, 'AliasA', { zone, recordName, target });
    new route53.AaaaRecord(this, 'AliasAaaa', { zone, recordName, target });

    // Deploy the built React app if it exists; otherwise a placeholder page.
    const webDist = path.join(__dirname, '..', '..', 'web', 'dist');
    new s3deploy.BucketDeployment(this, 'DeploySite', {
      destinationBucket: siteBucket,
      distribution,
      distributionPaths: ['/*'],
      sources: [
        fs.existsSync(webDist)
          ? s3deploy.Source.asset(webDist)
          : s3deploy.Source.data(
              'index.html',
              '<!doctype html><meta charset="utf-8"><title>Job Copilot</title><h1>Job Copilot</h1><p>Placeholder until the React app is built.</p>',
            ),
        // Listed last so it wins over any local web/public/config.json that ended up in dist.
        // The React app reads this at startup, so no Cognito ids are baked into the build.
        s3deploy.Source.jsonData('config.json', {
          region: this.region,
          userPoolId: props.cognito.userPoolId,
          clientId: props.cognito.clientId,
          cognitoDomain: props.cognito.domain,
        }),
      ],
    });

    new cdk.CfnOutput(this, 'SiteUrl', { value: `https://${config.appDomain}` });
    new cdk.CfnOutput(this, 'McpConnectorUrl', {
      value: `https://${config.appDomain}/mcp`,
      description: 'Add this as a custom connector in Claude; send the mcpApiKey from the secret as a bearer token',
    });
  }
}
