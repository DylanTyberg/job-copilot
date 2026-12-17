import * as cdk from 'aws-cdk-lib/core';
import { Construct } from 'constructs';
import * as budgets from 'aws-cdk-lib/aws-budgets';
import * as cloudwatch from 'aws-cdk-lib/aws-cloudwatch';
import * as cwActions from 'aws-cdk-lib/aws-cloudwatch-actions';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as sns from 'aws-cdk-lib/aws-sns';
import * as sqs from 'aws-cdk-lib/aws-sqs';
import { AppConfig } from './config';

export interface GuardrailsStackProps extends cdk.StackProps {
  readonly config: AppConfig;
  readonly topic: sns.ITopic;
  readonly functions: { name: string; fn: lambda.IFunction }[];
  readonly dlq: sqs.IQueue;
}

export class GuardrailsStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props: GuardrailsStackProps) {
    super(scope, id, props);
    const { config, topic } = props;
    const alarmAction = new cwActions.SnsAction(topic);

    // Any function error in a five-minute window.
    for (const { name, fn } of props.functions) {
      const alarm = fn
        .metricErrors({ period: cdk.Duration.minutes(5), statistic: 'Sum' })
        .createAlarm(this, `${name}Errors`, {
          alarmDescription: `${name} Lambda reported errors`,
          threshold: 1,
          evaluationPeriods: 1,
          comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
          treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
        });
      alarm.addAlarmAction(alarmAction);
    }

    // Anything in the failed-work queue needs a look.
    const dlqAlarm = props.dlq
      .metricApproximateNumberOfMessagesVisible({ period: cdk.Duration.minutes(5) })
      .createAlarm(this, 'FailedWorkQueueNotEmpty', {
        alarmDescription: 'A background job failed and is waiting in the dead letter queue',
        threshold: 1,
        evaluationPeriods: 1,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
      });
    dlqAlarm.addAlarmAction(alarmAction);

    // Account-wide monthly budget (not filtered to this project).
    const subscribers = [{ subscriptionType: 'EMAIL', address: config.alertEmail }];
    new budgets.CfnBudget(this, 'MonthlyBudget', {
      budget: {
        budgetName: 'job-copilot-monthly',
        budgetType: 'COST',
        timeUnit: 'MONTHLY',
        budgetLimit: { amount: config.monthlyBudgetUsd, unit: 'USD' },
      },
      notificationsWithSubscribers: [
        ...[50, 80, 100].map((threshold) => ({
          notification: {
            notificationType: 'ACTUAL',
            comparisonOperator: 'GREATER_THAN',
            threshold,
            thresholdType: 'PERCENTAGE',
          },
          subscribers,
        })),
        {
          notification: {
            notificationType: 'FORECASTED',
            comparisonOperator: 'GREATER_THAN',
            threshold: 100,
            thresholdType: 'PERCENTAGE',
          },
          subscribers,
        },
      ],
    });
  }
}
