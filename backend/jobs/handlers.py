"""Placeholder handlers for the event-driven functions."""
import json
import logging

log = logging.getLogger()
log.setLevel(logging.INFO)


def scout(event, context):
    """Role scout. Runs daily (EventBridge) and on demand (the Scan now button)."""
    from app.config import settings

    from . import scout as scout_job

    profile_id = (event or {}).get("profileId") or settings().default_profile
    status = scout_job.run(profile_id, seconds_left=lambda: context.get_remaining_time_in_millis() / 1000)
    return status.model_dump()


def mail(event, context):
    """Inbound email processor (S3 object created under mail/)."""
    log.info("mail invoked: %s", json.dumps(event))
    return {"ok": True}


def brief(event, context):
    """Company brief worker (async invoke)."""
    log.info("brief invoked: %s", json.dumps(event))
    return {"ok": True}
