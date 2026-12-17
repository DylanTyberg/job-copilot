"""Placeholder handlers for the event-driven functions."""
import json
import logging

log = logging.getLogger()
log.setLevel(logging.INFO)


def scout(event, context):
    """Daily role scout (EventBridge schedule)."""
    log.info("scout invoked: %s", json.dumps(event))
    return {"ok": True}


def mail(event, context):
    """Inbound email processor (S3 object created under mail/)."""
    log.info("mail invoked: %s", json.dumps(event))
    return {"ok": True}


def brief(event, context):
    """Company brief worker (async invoke)."""
    log.info("brief invoked: %s", json.dumps(event))
    return {"ok": True}
