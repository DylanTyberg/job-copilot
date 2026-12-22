"""Starts the brief Lambda and decides when a brief should be made on its own."""
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import boto3

from . import store
from .config import settings
from .models import Application, Brief

log = logging.getLogger(__name__)

# The brief Lambda times out after 10 minutes, so a "running" record older than this is stale.
STALE_AFTER = timedelta(minutes=12)
# Moving an application to one of these stages makes a brief if there is no recent one.
AUTO_STAGES = {"screen", "interview"}
FRESH_FOR = timedelta(days=30)


class BriefAlreadyRunning(Exception):
    pass


@lru_cache(maxsize=1)
def _lambda():
    return boto3.client("lambda")


def _invoke(profile_id: str, brief_id: str) -> None:
    _lambda().invoke(
        FunctionName=os.environ["BRIEF_FUNCTION_NAME"],
        InvocationType="Event",
        Payload=json.dumps({"profileId": profile_id, "briefId": brief_id}).encode(),
    )


def _age(iso: str) -> timedelta:
    if not iso:
        return timedelta.max
    return datetime.now(timezone.utc) - datetime.fromisoformat(iso.replace("Z", "+00:00"))


def is_running(brief: Brief) -> bool:
    return brief.status == "running" and _age(brief.requestedAt) < STALE_AFTER


def start(profile_id: str, company: str, role: str = "", app_id: str | None = None,
          trigger: str = "manual") -> Brief:
    """Creates (or refreshes) the record for this company and invokes the worker. Earlier content stays visible
    until the new run succeeds."""
    bid = store.brief_id(company)
    existing = store.get_brief(profile_id, bid)
    if existing and is_running(existing):
        raise BriefAlreadyRunning(company)
    if existing is None and len(store.list_briefs(profile_id)) >= store.MAX_BRIEFS:
        raise store.BriefLimitReached(f"You can keep up to {store.MAX_BRIEFS} briefs. Delete one first.")
    base = existing or Brief(briefId=bid, company=company.strip(), requestedAt="")
    record = base.model_copy(update={
        "company": company.strip() if existing is None else existing.company,
        "role": role.strip(),
        "appId": app_id,
        "trigger": trigger,
        "status": "running",
        "error": "",
        "requestedAt": store._now(),
    })
    store.put_brief(profile_id, record)
    try:
        _invoke(profile_id, bid)
    except Exception:
        store.put_brief(profile_id, record.model_copy(update={"status": "failed", "error": "Could not start the brief worker"}))
        raise
    return record


def auto_start(profile_id: str, app: Application) -> Brief | None:
    """Called when an application moves forward. Never raises: a brief is a bonus, not part of the move."""
    try:
        if profile_id != settings().default_profile or app.stage not in AUTO_STAGES:
            return None
        if not os.environ.get("BRIEF_FUNCTION_NAME"):
            return None
        existing = store.get_brief(profile_id, store.brief_id(app.company))
        if existing and (is_running(existing) or (existing.status == "ready" and _age(existing.finishedAt) < FRESH_FOR)):
            return None
        return start(profile_id, app.company, app.title, app.appId, trigger="stage")
    except Exception:
        log.exception("could not start an automatic brief for %s", app.company)
        return None
