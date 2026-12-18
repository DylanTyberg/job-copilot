"""DynamoDB access for facts and preferences. Everything is scoped by profileId."""
import os
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from .models import (
    Application,
    ApplicationInput,
    DiscoveredCompany,
    Fact,
    FactInput,
    Posting,
    Preferences,
    ScanStatus,
    StageEvent,
)

MAX_FACTS = 500
MAX_APPLICATIONS = 300
PREFS_SORT_KEY = "CONFIG"
SCAN_SORT_KEY = "SCAN"
DISCOVERED_PREFIX = "DISC#"
CURSOR_SORT_KEY = "DISCOVERY_CURSOR"
USAGE_PREFIX = "USAGE#"
APP_PREFIX = "APP#"
POSTING_TTL_DAYS = 90


class FactLimitReached(Exception):
    pass


class ApplicationLimitReached(Exception):
    pass


@lru_cache(maxsize=1)
def _dynamodb():
    return boto3.resource("dynamodb")


def _facts_table():
    return _dynamodb().Table(os.environ["FACTS_TABLE"])


def _pipeline_table():
    return _dynamodb().Table(os.environ["PIPELINE_TABLE"])


def _postings_table():
    return _dynamodb().Table(os.environ["POSTINGS_TABLE"])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _plain(value: Any) -> Any:
    """DynamoDB returns numbers as Decimal; turn them back into ints and floats."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


def _to_fact(item: dict) -> Fact:
    data = _plain(item)
    data.pop("profileId", None)
    return Fact(**data)


# ------------------------------------------------------------------- facts

def list_facts(profile_id: str) -> list[Fact]:
    table = _facts_table()
    items: list[dict] = []
    kwargs: dict[str, Any] = {"KeyConditionExpression": Key("profileId").eq(profile_id)}
    while True:
        page = table.query(**kwargs)
        items.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    facts = [_to_fact(item) for item in items]
    return sorted(facts, key=lambda f: (f.type, f.title.lower()))


def get_fact(profile_id: str, fact_id: str) -> Fact | None:
    item = _facts_table().get_item(Key={"profileId": profile_id, "factId": fact_id}).get("Item")
    return _to_fact(item) if item else None


def _count_facts(profile_id: str) -> int:
    response = _facts_table().query(
        KeyConditionExpression=Key("profileId").eq(profile_id), Select="COUNT"
    )
    return response["Count"]


def create_fact(profile_id: str, data: FactInput) -> Fact:
    if _count_facts(profile_id) >= MAX_FACTS:
        raise FactLimitReached(f"A profile can hold at most {MAX_FACTS} facts")
    now = _now()
    fact = Fact(factId=f"f_{uuid.uuid4().hex[:12]}", createdAt=now, updatedAt=now, **data.model_dump())
    _facts_table().put_item(Item={"profileId": profile_id, **fact.model_dump()})
    return fact


def update_fact(profile_id: str, fact_id: str, data: FactInput) -> Fact | None:
    existing = get_fact(profile_id, fact_id)
    if existing is None:
        return None
    fact = Fact(
        factId=fact_id,
        createdAt=existing.createdAt,
        updatedAt=_now(),
        **data.model_dump(),
    )
    _facts_table().put_item(Item={"profileId": profile_id, **fact.model_dump()})
    return fact


def delete_fact(profile_id: str, fact_id: str) -> bool:
    try:
        _facts_table().delete_item(
            Key={"profileId": profile_id, "factId": fact_id},
            ConditionExpression="attribute_exists(factId)",
        )
        return True
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


_TOKEN = re.compile(r"[a-z0-9+#.]+")


def _tokens(text: str) -> list[str]:
    return [t.strip(".") for t in _TOKEN.findall(text.lower()) if t.strip(".")]


def search_facts(
    profile_id: str,
    query: str = "",
    type: str | None = None,
    tags: list[str] | None = None,
    limit: int = 10,
) -> list[Fact]:
    """Simple weighted keyword search. Fine at a few hundred facts; no vector store needed."""
    limit = max(1, min(limit, 50))
    wanted_tags = [t.strip().lower() for t in (tags or []) if t.strip()]
    facts = [
        f
        for f in list_facts(profile_id)
        if (type is None or f.type == type) and all(t in f.tags for t in wanted_tags)
    ]
    terms = _tokens(query)
    if not terms:
        return facts[:limit]

    scored: list[tuple[int, str, Fact]] = []
    for fact in facts:
        fields = [
            (3, set(_tokens(fact.title))),
            (3, set(fact.tags) | {tok for tag in fact.tags for tok in _tokens(tag)}),
            (2, set(_tokens(fact.org))),
            (2, set(_tokens(fact.text))),
            (1, set(_tokens(fact.details))),
        ]
        score = sum(weight for term in terms for weight, vocab in fields if term in vocab)
        if score > 0:
            scored.append((score, fact.updatedAt, fact))
    scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [fact for _, _, fact in scored[:limit]]


# ------------------------------------------------------------- preferences

def get_preferences(profile_id: str) -> Preferences:
    item = _pipeline_table().get_item(Key={"profileId": profile_id, "sk": PREFS_SORT_KEY}).get("Item")
    if not item:
        return Preferences()
    data = _plain(item)
    data.pop("profileId", None)
    data.pop("sk", None)
    return Preferences(**data)


def put_preferences(profile_id: str, prefs: Preferences) -> Preferences:
    item = {"profileId": profile_id, "sk": PREFS_SORT_KEY, **prefs.model_dump(exclude_none=True)}
    _pipeline_table().put_item(Item=item)
    return prefs


# ---------------------------------------------------------------- postings

def _to_posting(item: dict) -> Posting:
    data = _plain(item)
    for key in ("profileId", "ttl"):
        data.pop(key, None)
    return Posting(**data)


def put_posting(profile_id: str, posting: Posting) -> None:
    ttl = int(datetime.now(timezone.utc).timestamp()) + POSTING_TTL_DAYS * 86400
    item = {"profileId": profile_id, "ttl": ttl, **posting.model_dump(exclude_none=True)}
    _postings_table().put_item(Item=item)


def get_posting(profile_id: str, posting_key: str) -> Posting | None:
    item = _postings_table().get_item(Key={"profileId": profile_id, "postingKey": posting_key}).get("Item")
    return _to_posting(item) if item else None


def list_postings(profile_id: str, status: str | None = None) -> list[Posting]:
    """Highest score first; ties go to the most recently seen."""
    table = _postings_table()
    postings: list[Posting] = []
    kwargs: dict[str, Any] = {"KeyConditionExpression": Key("profileId").eq(profile_id)}
    while True:
        page = table.query(**kwargs)
        postings += [_to_posting(i) for i in page["Items"]]
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    if status:
        postings = [p for p in postings if p.status == status]
    postings.sort(key=lambda p: (p.score, p.firstSeenAt), reverse=True)
    return postings


def seen_posting_keys(profile_id: str) -> set[str]:
    table = _postings_table()
    keys: set[str] = set()
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("profileId").eq(profile_id),
        "ProjectionExpression": "postingKey",
    }
    while True:
        page = table.query(**kwargs)
        keys |= {i["postingKey"] for i in page["Items"]}
        if "LastEvaluatedKey" not in page:
            return keys
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def set_posting_status(profile_id: str, posting_key: str, status: str, app_id: str | None = None) -> Posting | None:
    values: dict[str, Any] = {":s": status}
    update = "SET #st = :s"
    if app_id:
        update += ", appId = :a"
        values[":a"] = app_id
    try:
        item = _postings_table().update_item(
            Key={"profileId": profile_id, "postingKey": posting_key},
            UpdateExpression=update,
            ConditionExpression="attribute_exists(postingKey)",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues=values,
            ReturnValues="ALL_NEW",
        )["Attributes"]
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return None
        raise
    return _to_posting(item)


# ------------------------------------------------------------ applications

def _to_application(item: dict) -> Application:
    data = _plain(item)
    for key in ("profileId", "sk", "stageKey"):
        data.pop(key, None)
    return Application(**data)


def _application_item(profile_id: str, app: Application) -> dict:
    return {
        "profileId": profile_id,
        "sk": APP_PREFIX + app.appId,
        "stageKey": f"{app.stage}#{app.updatedAt}",
        **app.model_dump(exclude_none=True),
    }


def list_applications(profile_id: str) -> list[Application]:
    table = _pipeline_table()
    apps: list[Application] = []
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("profileId").eq(profile_id) & Key("sk").begins_with(APP_PREFIX)
    }
    while True:
        page = table.query(**kwargs)
        apps += [_to_application(i) for i in page["Items"]]
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    apps.sort(key=lambda a: a.updatedAt, reverse=True)
    return apps


def get_application(profile_id: str, app_id: str) -> Application | None:
    item = _pipeline_table().get_item(Key={"profileId": profile_id, "sk": APP_PREFIX + app_id}).get("Item")
    return _to_application(item) if item else None


def create_application(
    profile_id: str, data: ApplicationInput, posting_key: str | None = None, source: str = "manual"
) -> Application:
    if len(list_applications(profile_id)) >= MAX_APPLICATIONS:
        raise ApplicationLimitReached(f"Limit of {MAX_APPLICATIONS} applications reached")
    now = _now()
    app = Application(
        **data.model_dump(),
        appId="a_" + uuid.uuid4().hex[:12],
        postingKey=posting_key,
        createdAt=now,
        updatedAt=now,
        history=[StageEvent(stage=data.stage, at=now, source=source)],
    )
    _pipeline_table().put_item(Item=_application_item(profile_id, app))
    return app


def update_application(
    profile_id: str, app_id: str, data: ApplicationInput, source: str = "manual"
) -> Application | None:
    """Replaces the editable fields. A changed stage is appended to the history."""
    current = get_application(profile_id, app_id)
    if current is None:
        return None
    now = _now()
    history = list(current.history)
    if data.stage != current.stage:
        history.append(StageEvent(stage=data.stage, at=now, source=source))
    updated = current.model_copy(update={**data.model_dump(), "updatedAt": now, "history": history})
    _pipeline_table().put_item(Item=_application_item(profile_id, updated))
    return updated


def delete_application(profile_id: str, app_id: str) -> bool:
    try:
        _pipeline_table().delete_item(
            Key={"profileId": profile_id, "sk": APP_PREFIX + app_id},
            ConditionExpression="attribute_exists(sk)",
        )
        return True
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def track_posting(profile_id: str, posting_key: str) -> Application | None:
    """Turns a posting into a pipeline item. Idempotent: tracking twice returns the same application."""
    posting = get_posting(profile_id, posting_key)
    if posting is None:
        return None
    if posting.appId:
        existing = get_application(profile_id, posting.appId)
        if existing:
            return existing
    app = create_application(
        profile_id,
        ApplicationInput(company=posting.company, title=posting.title, url=posting.url, stage="saved"),
        posting_key=posting_key,
        source="scout",
    )
    set_posting_status(profile_id, posting_key, "tracked", app_id=app.appId)
    return app


# -------------------------------------------------------------------- scan

def get_scan(profile_id: str) -> ScanStatus:
    item = _pipeline_table().get_item(Key={"profileId": profile_id, "sk": SCAN_SORT_KEY}).get("Item")
    if not item:
        return ScanStatus()
    data = _plain(item)
    data.pop("profileId", None)
    data.pop("sk", None)
    return ScanStatus(**data)


def put_scan(profile_id: str, status: ScanStatus) -> None:
    _pipeline_table().put_item(Item={"profileId": profile_id, "sk": SCAN_SORT_KEY, **status.model_dump()})


# -------------------------------------------------------------- discovery

def _to_discovered(item: dict) -> DiscoveredCompany:
    data = _plain(item)
    for key in ("profileId", "sk"):
        data.pop(key, None)
    return DiscoveredCompany(**data)


def list_discovered(profile_id: str) -> list[DiscoveredCompany]:
    table = _pipeline_table()
    found: list[DiscoveredCompany] = []
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("profileId").eq(profile_id) & Key("sk").begins_with(DISCOVERED_PREFIX)
    }
    while True:
        page = table.query(**kwargs)
        found += [_to_discovered(i) for i in page["Items"]]
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    found.sort(key=lambda c: (c.status != "active", -c.hits, c.name.lower()))
    return found


def get_discovered(profile_id: str, company_key: str) -> DiscoveredCompany | None:
    item = _pipeline_table().get_item(Key={"profileId": profile_id, "sk": DISCOVERED_PREFIX + company_key}).get("Item")
    return _to_discovered(item) if item else None


def put_discovered(profile_id: str, company: DiscoveredCompany) -> None:
    _pipeline_table().put_item(
        Item={"profileId": profile_id, "sk": DISCOVERED_PREFIX + company.companyKey, **company.model_dump()}
    )


def set_discovered_status(profile_id: str, company_key: str, status: str, note: str = "") -> DiscoveredCompany | None:
    company = get_discovered(profile_id, company_key)
    if company is None:
        return None
    company = company.model_copy(update={"status": status, "note": note})
    put_discovered(profile_id, company)
    return company


def dismiss_new_postings(profile_id: str, company_key: str) -> int:
    """Dismisses every still-new posting from one board. Used when a company is ignored."""
    count = 0
    for posting in list_postings(profile_id, "new"):
        if posting.postingKey.startswith(company_key + ":"):
            set_posting_status(profile_id, posting.postingKey, "dismissed")
            count += 1
    return count


def get_cursor(profile_id: str) -> int:
    item = _pipeline_table().get_item(Key={"profileId": profile_id, "sk": CURSOR_SORT_KEY}).get("Item")
    return int(item["position"]) if item else 0


def put_cursor(profile_id: str, position: int) -> None:
    _pipeline_table().put_item(Item={"profileId": profile_id, "sk": CURSOR_SORT_KEY, "position": position})


def search_credits_used(profile_id: str, month: str) -> int:
    item = _pipeline_table().get_item(Key={"profileId": profile_id, "sk": USAGE_PREFIX + month}).get("Item")
    return int(item["credits"]) if item else 0


def add_search_credits(profile_id: str, month: str, credits: int) -> int:
    """Atomically adds to this month's search-credit counter and returns the new total."""
    item = _pipeline_table().update_item(
        Key={"profileId": profile_id, "sk": USAGE_PREFIX + month},
        UpdateExpression="ADD credits :c",
        ExpressionAttributeValues={":c": credits},
        ReturnValues="UPDATED_NEW",
    )["Attributes"]
    return int(item["credits"])
