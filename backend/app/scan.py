"""Starts the scout Lambda on demand and tracks whether a scan is already running."""
import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import boto3

from . import store
from .models import ScanStatus

# The scout Lambda times out after 15 minutes, so a "running" status older than this is stale.
STALE_AFTER = timedelta(minutes=16)


class ScanAlreadyRunning(Exception):
    pass


@lru_cache(maxsize=1)
def _lambda():
    return boto3.client("lambda")


def _invoke(profile_id: str) -> None:
    import json

    _lambda().invoke(
        FunctionName=os.environ["SCOUT_FUNCTION_NAME"],
        InvocationType="Event",
        Payload=json.dumps({"profileId": profile_id, "trigger": "manual"}).encode(),
    )


def _is_running(status: ScanStatus) -> bool:
    if status.state != "running" or not status.startedAt:
        return False
    started = datetime.fromisoformat(status.startedAt.replace("Z", "+00:00"))
    return datetime.now(timezone.utc) - started < STALE_AFTER


def start(profile_id: str) -> ScanStatus:
    if _is_running(store.get_scan(profile_id)):
        raise ScanAlreadyRunning()
    status = ScanStatus(state="running", startedAt=store._now())
    store.put_scan(profile_id, status)
    try:
        _invoke(profile_id)
    except Exception:
        store.put_scan(profile_id, ScanStatus(state="error", warnings=["Could not start the scout"]))
        raise
    return status
