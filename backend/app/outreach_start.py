"""Starts the outreach worker Lambda: for one posting (a button press) or for every eligible role (after a scan)."""
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import boto3

from . import store
from .models import Outreach, Posting

log = logging.getLogger(__name__)

# The worker times out after 15 minutes, so a "running" record older than this is stale.
STALE_AFTER = timedelta(minutes=20)


class OutreachAlreadyRunning(Exception):
    pass


@lru_cache(maxsize=1)
def _lambda():
    return boto3.client("lambda")


def _invoke(payload: dict) -> None:
    _lambda().invoke(
        FunctionName=os.environ["OUTREACH_FUNCTION_NAME"],
        InvocationType="Event",
        Payload=json.dumps(payload).encode(),
    )


def _is_running(record: Outreach) -> bool:
    try:
        started = datetime.fromisoformat(record.requestedAt.replace("Z", "+00:00"))
    except ValueError:
        return False
    return record.status == "running" and datetime.now(timezone.utc) - started < STALE_AFTER


def start_one(profile_id: str, posting: Posting) -> Outreach:
    """Marks the posting's record as running (earlier drafts stay visible) and invokes the worker for it."""
    oid = store.outreach_id(posting.postingKey)
    existing = store.get_outreach(profile_id, oid)
    if existing and _is_running(existing):
        raise OutreachAlreadyRunning(posting.company)
    base = existing or Outreach(outreachId=oid, postingKey=posting.postingKey, company=posting.company,
                                title=posting.title, requestedAt="")
    record = base.model_copy(update={
        "company": posting.company, "title": posting.title, "url": posting.url, "score": posting.score,
        "trigger": "manual", "status": "running", "error": "", "requestedAt": store._now(),
    })
    store.put_outreach(profile_id, record)
    try:
        _invoke({"profileId": profile_id, "postingKey": posting.postingKey, "trigger": "manual"})
    except Exception:
        store.put_outreach(profile_id, record.model_copy(update={"status": "failed", "error": "Could not start the outreach worker"}))
        raise
    return record


def start_sweep(profile_id: str) -> None:
    """Drafts for every role at or above your outreach score that has no draft yet."""
    _invoke({"profileId": profile_id, "trigger": "manual"})


def after_scan(profile_id: str) -> bool:
    """Called when a scan finishes. Never raises: drafting is a bonus, not part of the scan."""
    try:
        if not os.environ.get("OUTREACH_FUNCTION_NAME"):
            return False
        if not store.get_preferences(profile_id).outreachAuto:
            return False
        _invoke({"profileId": profile_id, "trigger": "scan"})
        return True
    except Exception:
        log.exception("could not start outreach after the scan")
        return False
