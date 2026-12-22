"""Entry points for the event-driven functions."""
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
    from urllib.parse import unquote_plus

    import boto3

    from app.config import settings

    from . import mailproc

    s3 = boto3.client("s3")
    results = []
    for record in (event or {}).get("Records", []):
        bucket = record["s3"]["bucket"]["name"]
        key = unquote_plus(record["s3"]["object"]["key"])
        try:
            raw = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
            item = mailproc.process(settings().default_profile, key, raw)
            results.append({"key": key, "status": item.status if item else "skipped"})
        except Exception:
            # Let Lambda retry once and then send the event to the dead letter queue.
            log.exception("could not process %s", key)
            raise
    return {"processed": results}


def brief(event, context):
    """Company brief worker. Invoked asynchronously with {profileId, briefId} by the API or the mail processor."""
    from app.config import settings

    from . import brief as brief_job

    profile_id = (event or {}).get("profileId") or settings().default_profile
    brief_id = (event or {}).get("briefId")
    if not brief_id:
        log.error("brief invoked without a briefId: %s", json.dumps(event))
        return {"ok": False}
    result = brief_job.run(profile_id, brief_id)
    return {"ok": result.status == "ready", "status": result.status, "error": result.error}


def outreach(event, context):
    """Outreach worker. Invoked asynchronously with {profileId, trigger, postingKey?} by the scout or the API."""
    from app.config import settings

    from . import outreach as outreach_job

    event = event or {}
    profile_id = event.get("profileId") or settings().default_profile
    result = outreach_job.sweep(
        profile_id,
        posting_key=event.get("postingKey"),
        trigger=event.get("trigger") or "scan",
        seconds_left=lambda: context.get_remaining_time_in_millis() / 1000,
    )
    return result
