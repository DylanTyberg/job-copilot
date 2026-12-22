"""One place to send an alert email through the SNS topic."""
import os

import boto3


def alert(subject: str, body: str, severity: str) -> None:
    topic = os.environ.get("ALERTS_TOPIC_ARN")
    if not topic:
        return
    boto3.client("sns").publish(
        TopicArn=topic,
        Subject=subject[:100],
        Message=body,
        MessageAttributes={"severity": {"DataType": "String", "StringValue": severity}},
    )
