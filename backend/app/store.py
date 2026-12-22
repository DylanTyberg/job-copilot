"""DynamoDB access for facts and preferences. Everything is scoped by profileId."""
import hashlib
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from .models import (
    Application,
    ApplicationInput,
    AlertJob,
    DiscoveredCompany,
    Example,
    Fact,
    Brief,
    FactInput,
    MailItem,
    Outreach,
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
MAIL_PREFIX = "MAIL#"
BRIEF_PREFIX = "BRIEF#"
MAX_BRIEFS = 100
OUTREACH_PREFIX = "OUTREACH#"
CONTACTS_PREFIX = "CONTACTS#"
MAX_OUTREACH = 300
EXAMPLE_PREFIX = "EX#"
ALERT_PREFIX = "ALERT#"
LEVEL_PREFIX = "LEVEL#"
LEVEL_KEEP_DAYS = 45
MAX_LEVELS = 6000
MAX_ALERT_JOBS = 400
ALERT_KEEP_DAYS = 21
MAX_EXAMPLES = 200
MAX_MAIL_ITEMS = 300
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


def delete_posting(profile_id: str, posting_key: str) -> Posting | None:
    """Removes a role for good: the posting, its outreach drafts and any application tracked from it.
    Company briefs and the contacts cache are per company, so they stay. Returns None if there was no such role."""
    posting = get_posting(profile_id, posting_key)
    if posting is None:
        return None
    app_ids = {a.appId for a in list_applications(profile_id) if a.postingKey == posting_key}
    if posting.appId:
        app_ids.add(posting.appId)
    for app_id in app_ids:
        delete_application(profile_id, app_id)
    _pipeline_table().delete_item(Key={"profileId": profile_id, "sk": OUTREACH_PREFIX + outreach_id(posting_key)})
    _postings_table().delete_item(Key={"profileId": profile_id, "postingKey": posting_key})
    return posting


def set_posting_status(profile_id: str, posting_key: str, status: str, app_id: str | None = None,
                       reason: str | None = None) -> Posting | None:
    values: dict[str, Any] = {":s": status}
    update = "SET #st = :s"
    if reason is not None:
        update += ", dismissReason = :r"
        values[":r"] = reason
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


ADZUNA_CURSOR_SORT_KEY = "ADZUNA_CURSOR"


def get_cursor(profile_id: str, sort_key: str = CURSOR_SORT_KEY) -> int:
    item = _pipeline_table().get_item(Key={"profileId": profile_id, "sk": sort_key}).get("Item")
    return int(item["position"]) if item else 0


def put_cursor(profile_id: str, position: int, sort_key: str = CURSOR_SORT_KEY) -> None:
    _pipeline_table().put_item(Item={"profileId": profile_id, "sk": sort_key, "position": position})


def usage(profile_id: str, bucket: str) -> int:
    item = _pipeline_table().get_item(Key={"profileId": profile_id, "sk": USAGE_PREFIX + bucket}).get("Item")
    return int(item["credits"]) if item else 0


def add_usage(profile_id: str, bucket: str, amount: int = 1) -> int:
    """Atomically adds to a named counter (a month of search credits, a day of emails) and returns the total."""
    item = _pipeline_table().update_item(
        Key={"profileId": profile_id, "sk": USAGE_PREFIX + bucket},
        UpdateExpression="ADD credits :c",
        ExpressionAttributeValues={":c": amount},
        ReturnValues="UPDATED_NEW",
    )["Attributes"]
    return int(item["credits"])


def search_credits_used(profile_id: str, month: str) -> int:
    return usage(profile_id, month)


def add_search_credits(profile_id: str, month: str, credits: int) -> int:
    return add_usage(profile_id, month, credits)


# -------------------------------------------------------------------- mail

def _to_mail(item: dict) -> MailItem:
    data = _plain(item)
    for key in ("profileId", "sk"):
        data.pop(key, None)
    return MailItem(**data)


def get_mail(profile_id: str, mail_id: str) -> MailItem | None:
    item = _pipeline_table().get_item(Key={"profileId": profile_id, "sk": MAIL_PREFIX + mail_id}).get("Item")
    return _to_mail(item) if item else None


def put_mail(profile_id: str, mail: MailItem) -> None:
    _pipeline_table().put_item(
        Item={"profileId": profile_id, "sk": MAIL_PREFIX + mail.mailId, **mail.model_dump(exclude_none=True)}
    )


def list_mail(profile_id: str, status: str | None = None, limit: int = 100) -> list[MailItem]:
    """Newest first. Ids start with a timestamp, so the sort key order is time order."""
    table = _pipeline_table()
    items: list[MailItem] = []
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("profileId").eq(profile_id) & Key("sk").begins_with(MAIL_PREFIX),
        "ScanIndexForward": False,
    }
    while True:
        page = table.query(**kwargs)
        for raw in page["Items"]:
            mail = _to_mail(raw)
            if status is None or mail.status == status:
                items.append(mail)
        if len(items) >= limit or "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return items[:limit]


def prune_mail(profile_id: str, keep: int = MAX_MAIL_ITEMS) -> int:
    """Deletes the oldest mail records beyond `keep`. Returns how many were removed."""
    table = _pipeline_table()
    keys: list[str] = []
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("profileId").eq(profile_id) & Key("sk").begins_with(MAIL_PREFIX),
        "ProjectionExpression": "sk",
        "ScanIndexForward": False,
    }
    while True:
        page = table.query(**kwargs)
        keys += [i["sk"] for i in page["Items"]]
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    extra = keys[keep:]
    for sk in extra:
        table.delete_item(Key={"profileId": profile_id, "sk": sk})
    return len(extra)


# ------------------------------------------------------------------- briefs

def brief_id(company: str) -> str:
    """One brief per company: "Acme, Inc." and "ACME inc" share a record."""
    slug = re.sub(r"[^a-z0-9]+", "-", company.lower()).strip("-")
    slug = re.sub(r"-(inc|llc|ltd|corp|co)$", "", slug)
    return slug[:60] or "company"


class BriefLimitReached(Exception):
    pass


def get_brief(profile_id: str, bid: str) -> Brief | None:
    item = _pipeline_table().get_item(Key={"profileId": profile_id, "sk": BRIEF_PREFIX + bid}).get("Item")
    if not item:
        return None
    data = _plain(item)
    for key in ("profileId", "sk"):
        data.pop(key, None)
    return Brief(**data)


def put_brief(profile_id: str, brief: Brief) -> None:
    _pipeline_table().put_item(Item={"profileId": profile_id, "sk": BRIEF_PREFIX + brief.briefId, **brief.model_dump()})


def list_briefs(profile_id: str) -> list[Brief]:
    """Newest request first."""
    table = _pipeline_table()
    out: list[Brief] = []
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("profileId").eq(profile_id) & Key("sk").begins_with(BRIEF_PREFIX),
    }
    while True:
        page = table.query(**kwargs)
        for raw in page["Items"]:
            data = _plain(raw)
            for key in ("profileId", "sk"):
                data.pop(key, None)
            out.append(Brief(**data))
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return sorted(out, key=lambda b: b.requestedAt, reverse=True)


def delete_brief(profile_id: str, bid: str) -> bool:
    if get_brief(profile_id, bid) is None:
        return False
    _pipeline_table().delete_item(Key={"profileId": profile_id, "sk": BRIEF_PREFIX + bid})
    return True


# ----------------------------------------------------------------- outreach

def outreach_id(posting_key: str) -> str:
    """One outreach record per posting. Posting keys contain colons and URLs, so the id is a hash."""
    return hashlib.sha1(posting_key.encode()).hexdigest()[:16]


def get_outreach(profile_id: str, oid: str) -> Outreach | None:
    item = _pipeline_table().get_item(Key={"profileId": profile_id, "sk": OUTREACH_PREFIX + oid}).get("Item")
    if not item:
        return None
    data = _plain(item)
    for key in ("profileId", "sk"):
        data.pop(key, None)
    return Outreach(**data)


def put_outreach(profile_id: str, record: Outreach) -> None:
    _pipeline_table().put_item(
        Item={"profileId": profile_id, "sk": OUTREACH_PREFIX + record.outreachId, **record.model_dump()}
    )


def list_outreach(profile_id: str, handled: str | None = None) -> list[Outreach]:
    """Newest request first."""
    table = _pipeline_table()
    out: list[Outreach] = []
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("profileId").eq(profile_id) & Key("sk").begins_with(OUTREACH_PREFIX),
    }
    while True:
        page = table.query(**kwargs)
        for raw in page["Items"]:
            data = _plain(raw)
            for key in ("profileId", "sk"):
                data.pop(key, None)
            record = Outreach(**data)
            if handled is None or record.handled == handled:
                out.append(record)
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return sorted(out, key=lambda r: r.requestedAt, reverse=True)


def prune_outreach(profile_id: str, keep: int | None = None) -> int:
    """Deletes the oldest records beyond `keep`, preferring ones you already handled. Returns how many went."""
    keep = MAX_OUTREACH if keep is None else keep
    records = list_outreach(profile_id)
    if len(records) <= keep:
        return 0
    # Unhandled drafts last, so they survive; within a group, oldest first.
    doomed = sorted(records, key=lambda r: (r.handled == "new", r.requestedAt))[: len(records) - keep]
    for record in doomed:
        _pipeline_table().delete_item(Key={"profileId": profile_id, "sk": OUTREACH_PREFIX + record.outreachId})
    return len(doomed)


def get_contacts_cache(profile_id: str, company_slug: str) -> dict | None:
    """Contacts found earlier for a company, so several roles there cost one lookup."""
    item = _pipeline_table().get_item(Key={"profileId": profile_id, "sk": CONTACTS_PREFIX + company_slug}).get("Item")
    return _plain(item) if item else None


def put_contacts_cache(profile_id: str, company_slug: str, contacts: list[dict], source: str,
                       warnings: list[str], hunter_tried: bool = False) -> None:
    _pipeline_table().put_item(Item={
        "profileId": profile_id, "sk": CONTACTS_PREFIX + company_slug,
        "contacts": contacts, "source": source, "warnings": warnings, "hunterTried": hunter_tried,
        "fetchedAt": _now(),
    })


# ----------------------------------------------------------------- examples

class ExampleLimitReached(Exception):
    pass


def example_id(key: str) -> str:
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def _to_example(item: dict) -> Example:
    data = _plain(item)
    for key in ("profileId", "sk"):
        data.pop(key, None)
    return Example(**data)


def get_example(profile_id: str, eid: str) -> Example | None:
    item = _pipeline_table().get_item(Key={"profileId": profile_id, "sk": EXAMPLE_PREFIX + eid}).get("Item")
    return _to_example(item) if item else None


def put_example(profile_id: str, example: Example) -> None:
    _pipeline_table().put_item(Item={"profileId": profile_id, "sk": EXAMPLE_PREFIX + example.exampleId, **example.model_dump()})


def list_examples(profile_id: str) -> list[Example]:
    """Newest first."""
    table = _pipeline_table()
    out: list[Example] = []
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("profileId").eq(profile_id) & Key("sk").begins_with(EXAMPLE_PREFIX),
    }
    while True:
        page = table.query(**kwargs)
        out += [_to_example(i) for i in page["Items"]]
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return sorted(out, key=lambda e: e.createdAt, reverse=True)


def delete_example(profile_id: str, eid: str) -> bool:
    try:
        _pipeline_table().delete_item(
            Key={"profileId": profile_id, "sk": EXAMPLE_PREFIX + eid},
            ConditionExpression="attribute_exists(sk)",
        )
        return True
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


# ------------------------------------------------------------------- alerts

def _alert_sk(key: str) -> str:
    return ALERT_PREFIX + hashlib.sha1(key.encode()).hexdigest()[:16]


def put_alert_jobs(profile_id: str, jobs: list[AlertJob]) -> int:
    """Saves roles from an alert email, skipping ones already waiting. Returns how many were new."""
    table = _pipeline_table()
    added = 0
    for job in jobs:
        try:
            table.put_item(
                Item={"profileId": profile_id, "sk": _alert_sk(job.key), **job.model_dump(exclude_none=True)},
                ConditionExpression="attribute_not_exists(sk)",
            )
            added += 1
        except ClientError as error:
            if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
    return added


def list_alert_jobs(profile_id: str) -> list[AlertJob]:
    """Oldest first, so what has waited longest is looked at first."""
    table = _pipeline_table()
    out: list[AlertJob] = []
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("profileId").eq(profile_id) & Key("sk").begins_with(ALERT_PREFIX),
    }
    while True:
        page = table.query(**kwargs)
        for item in page["Items"]:
            data = _plain(item)
            for key in ("profileId", "sk"):
                data.pop(key, None)
            out.append(AlertJob(**data))
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return sorted(out, key=lambda a: a.receivedAt)


def delete_alert_job(profile_id: str, key: str) -> None:
    _pipeline_table().delete_item(Key={"profileId": profile_id, "sk": _alert_sk(key)})


def prune_alert_jobs(profile_id: str) -> int:
    """Drops roles that waited more than ALERT_KEEP_DAYS, and the oldest beyond MAX_ALERT_JOBS."""
    jobs = list_alert_jobs(profile_id)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=ALERT_KEEP_DAYS)).isoformat(timespec="seconds").replace("+00:00", "Z")
    doomed = [j for j in jobs if j.receivedAt and j.receivedAt < cutoff]
    doomed += [j for j in jobs if j not in doomed][: max(0, len(jobs) - len(doomed) - MAX_ALERT_JOBS)]
    for job in doomed:
        delete_alert_job(profile_id, job.key)
    return len(doomed)


# ------------------------------------------------------------ entry-level cache

def _level_sk(key: str) -> str:
    return LEVEL_PREFIX + hashlib.sha1(key.encode()).hexdigest()[:20]


def put_levels(profile_id: str, levels: dict[str, dict]) -> None:
    """Saves how open each role is to new graduates, by posting key, so a role is judged once.
    Each value holds label, years (or None), note and source."""
    if not levels:
        return
    now = _now()
    with _pipeline_table().batch_writer(overwrite_by_pkeys=["profileId", "sk"]) as writer:
        for key, value in levels.items():
            item = {"profileId": profile_id, "sk": _level_sk(key), "jobKey": key, "at": now,
                    **{k: v for k, v in value.items() if v is not None}}
            writer.put_item(Item=item)


def get_levels(profile_id: str) -> dict[str, dict]:
    """Every saved judgement, by posting key."""
    table = _pipeline_table()
    found: dict[str, dict] = {}
    kwargs: dict[str, Any] = {"KeyConditionExpression": Key("profileId").eq(profile_id) & Key("sk").begins_with(LEVEL_PREFIX)}
    while True:
        page = table.query(**kwargs)
        for item in page["Items"]:
            data = _plain(item)
            found[data["jobKey"]] = {k: data.get(k) for k in ("label", "years", "note", "source", "at")}
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return found


def prune_levels(profile_id: str) -> int:
    """Drops judgements older than LEVEL_KEEP_DAYS, and the oldest beyond MAX_LEVELS."""
    table = _pipeline_table()
    rows: list[tuple[str, str]] = []
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("profileId").eq(profile_id) & Key("sk").begins_with(LEVEL_PREFIX),
        "ProjectionExpression": "sk, #at",
        "ExpressionAttributeNames": {"#at": "at"},
    }
    while True:
        page = table.query(**kwargs)
        rows += [(item["sk"], item.get("at", "")) for item in page["Items"]]
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    cutoff = (datetime.now(timezone.utc) - timedelta(days=LEVEL_KEEP_DAYS)).isoformat(timespec="seconds").replace("+00:00", "Z")
    rows.sort(key=lambda r: r[1])
    old = [r for r in rows if r[1] < cutoff]
    rest = [r for r in rows if r[1] >= cutoff]
    doomed = old + rest[: max(0, len(rest) - MAX_LEVELS)]
    with table.batch_writer() as writer:
        for sk, _ in doomed:
            writer.delete_item(Key={"profileId": profile_id, "sk": sk})
    return len(doomed)
