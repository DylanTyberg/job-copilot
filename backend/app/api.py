"""Agent API. CloudFront sends /api/* here. Every route except health needs a Cognito access token."""
import os

from fastapi import Depends, FastAPI, HTTPException, Query, Response

from . import briefs, outreach_start, scan, spend, store
from .auth import User, current_user
from .config import settings
from .models import (
    Application,
    ApplicationInput,
    DiscoveredCompany,
    Fact,
    Brief,
    BriefRequest,
    Outreach,
    OutreachStart,
    OutreachUpdate,
    DismissInput,
    Example,
    ExampleCreate,
    ExampleUpdate,
    MAX_WATCHLIST,
    FactInput,
    MailItem,
    Posting,
    TryRequest,
    Preferences,
    ScanStatus,
    WatchCompany,
)

app = FastAPI(title="Job Copilot API")


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.get("/api/health")
def api_health() -> dict:
    return {"ok": True, "service": "api"}


@app.get("/api/me")
def me(user: User = Depends(current_user)) -> dict:
    return {"profileId": user.profile_id, "username": user.username, "groups": list(user.groups)}


# ------------------------------------------------------------------- facts

@app.get("/api/facts")
def list_facts(
    q: str = Query(default="", max_length=200),
    type: str | None = None,
    tag: str | None = None,
    user: User = Depends(current_user),
) -> list[Fact]:
    if q:
        return store.search_facts(user.profile_id, q, type=type, tags=[tag] if tag else None, limit=50)
    facts = store.list_facts(user.profile_id)
    return [f for f in facts if (type is None or f.type == type) and (tag is None or tag.lower() in f.tags)]


@app.post("/api/facts", status_code=201)
def create_fact(data: FactInput, user: User = Depends(current_user)) -> Fact:
    try:
        return store.create_fact(user.profile_id, data)
    except store.FactLimitReached as error:
        raise HTTPException(status_code=409, detail=str(error))


@app.get("/api/facts/{fact_id}")
def get_fact(fact_id: str, user: User = Depends(current_user)) -> Fact:
    fact = store.get_fact(user.profile_id, fact_id)
    if fact is None:
        raise HTTPException(status_code=404, detail="Fact not found")
    return fact


@app.put("/api/facts/{fact_id}")
def update_fact(fact_id: str, data: FactInput, user: User = Depends(current_user)) -> Fact:
    fact = store.update_fact(user.profile_id, fact_id, data)
    if fact is None:
        raise HTTPException(status_code=404, detail="Fact not found")
    return fact


@app.delete("/api/facts/{fact_id}", status_code=204)
def delete_fact(fact_id: str, user: User = Depends(current_user)) -> Response:
    if not store.delete_fact(user.profile_id, fact_id):
        raise HTTPException(status_code=404, detail="Fact not found")
    return Response(status_code=204)


# ------------------------------------------------------------- preferences

@app.get("/api/preferences")
def get_preferences(user: User = Depends(current_user)) -> Preferences:
    return store.get_preferences(user.profile_id)


@app.put("/api/preferences")
def put_preferences(prefs: Preferences, user: User = Depends(current_user)) -> Preferences:
    return store.put_preferences(user.profile_id, prefs)


# ---------------------------------------------------------------- postings

@app.get("/api/postings")
def list_postings(
    status: str = Query(default="new", pattern="^(new|tracked|dismissed|all)$"),
    user: User = Depends(current_user),
) -> list[Posting]:
    return store.list_postings(user.profile_id, None if status == "all" else status)


def _posting_or_404(profile_id: str, key: str) -> Posting:
    posting = store.get_posting(profile_id, key)
    if posting is None:
        raise HTTPException(status_code=404, detail="Posting not found")
    return posting


@app.post("/api/postings/{posting_key}/dismiss")
def dismiss_posting(posting_key: str, data: DismissInput | None = None, user: User = Depends(current_user)) -> Posting:
    """The reason is optional. It is kept so you (and later the evals) can see why roles were rejected."""
    posting = _posting_or_404(user.profile_id, posting_key)
    if posting.status == "tracked":
        raise HTTPException(status_code=409, detail="Tracked roles are managed from the pipeline")
    return store.set_posting_status(user.profile_id, posting_key, "dismissed", reason=(data or DismissInput()).reason) or posting


@app.delete("/api/postings/{posting_key}", status_code=204)
def delete_posting(posting_key: str, user: User = Depends(current_user)) -> Response:
    """Deletes the role whatever its status, including tracked ones: the application tracked from it goes too."""
    if user.profile_id != settings().default_profile:
        raise HTTPException(status_code=403, detail="Deleting roles is disabled for the demo profile")
    if store.delete_posting(user.profile_id, posting_key) is None:
        raise HTTPException(status_code=404, detail="Posting not found")
    return Response(status_code=204)


@app.post("/api/postings/{posting_key}/restore")
def restore_posting(posting_key: str, user: User = Depends(current_user)) -> Posting:
    posting = _posting_or_404(user.profile_id, posting_key)
    if posting.status != "dismissed":
        return posting
    return store.set_posting_status(user.profile_id, posting_key, "new") or posting


@app.post("/api/postings/{posting_key}/track", status_code=201)
def track_posting(posting_key: str, user: User = Depends(current_user)) -> Application:
    _posting_or_404(user.profile_id, posting_key)
    try:
        app_item = store.track_posting(user.profile_id, posting_key)
    except store.ApplicationLimitReached as error:
        raise HTTPException(status_code=409, detail=str(error))
    if app_item is None:
        raise HTTPException(status_code=404, detail="Posting not found")
    return app_item


# ------------------------------------------------------------ applications

@app.get("/api/applications")
def list_applications(user: User = Depends(current_user)) -> list[Application]:
    return store.list_applications(user.profile_id)


@app.post("/api/applications", status_code=201)
def create_application(data: ApplicationInput, user: User = Depends(current_user)) -> Application:
    try:
        return store.create_application(user.profile_id, data)
    except store.ApplicationLimitReached as error:
        raise HTTPException(status_code=409, detail=str(error))


@app.put("/api/applications/{app_id}")
def update_application(app_id: str, data: ApplicationInput, user: User = Depends(current_user)) -> Application:
    before = store.get_application(user.profile_id, app_id)
    updated = store.update_application(user.profile_id, app_id, data)
    if updated is None:
        raise HTTPException(status_code=404, detail="Application not found")
    if before is not None and before.stage != updated.stage:
        briefs.auto_start(user.profile_id, updated)
    return updated


@app.delete("/api/applications/{app_id}", status_code=204)
def delete_application(app_id: str, user: User = Depends(current_user)) -> Response:
    if not store.delete_application(user.profile_id, app_id):
        raise HTTPException(status_code=404, detail="Application not found")
    return Response(status_code=204)


# -------------------------------------------------------------------- scan

@app.get("/api/scan")
def get_scan(user: User = Depends(current_user)) -> ScanStatus:
    # What this month has cost so far is read live, not stored with the scan.
    return store.get_scan(user.profile_id).model_copy(update={
        "monthSpentMicros": spend.month_spent_micros(user.profile_id),
        "monthBudgetMicros": spend.budget_micros(),
    })


@app.post("/api/scan", status_code=202)
def start_scan(user: User = Depends(current_user)) -> ScanStatus:
    # Scans call Bedrock, so the shared demo profile cannot start them.
    if user.profile_id != settings().default_profile:
        raise HTTPException(status_code=403, detail="Scanning is disabled for the demo profile")
    try:
        return scan.start(user.profile_id)
    except scan.ScanAlreadyRunning:
        raise HTTPException(status_code=409, detail="A scan is already running")


# -------------------------------------------------------------- discovered

@app.get("/api/discovered")
def list_discovered(user: User = Depends(current_user)) -> list[DiscoveredCompany]:
    return store.list_discovered(user.profile_id)


def _discovered_or_404(profile_id: str, company_key: str) -> DiscoveredCompany:
    company = store.get_discovered(profile_id, company_key)
    if company is None:
        raise HTTPException(status_code=404, detail="Company not found")
    return company


@app.post("/api/discovered/{company_key}/watch")
def watch_company(company_key: str, user: User = Depends(current_user)) -> DiscoveredCompany:
    """Moves a discovered company onto your watchlist so it is always scanned."""
    company = _discovered_or_404(user.profile_id, company_key)
    prefs = store.get_preferences(user.profile_id)
    already = any(w.ats == company.ats and w.boardToken == company.token for w in prefs.watchlist)
    if not already:
        if len(prefs.watchlist) >= MAX_WATCHLIST:
            raise HTTPException(status_code=409, detail=f"The watchlist is full ({MAX_WATCHLIST:,} companies)")
        prefs.watchlist.append(WatchCompany(name=company.name[:80], ats=company.ats, boardToken=company.token))
        store.put_preferences(user.profile_id, prefs)
    return store.set_discovered_status(user.profile_id, company_key, "watched") or company


@app.post("/api/discovered/{company_key}/ignore")
def ignore_company(company_key: str, user: User = Depends(current_user)) -> DiscoveredCompany:
    """Stops scanning a discovered company and dismisses its new roles."""
    company = _discovered_or_404(user.profile_id, company_key)
    store.dismiss_new_postings(user.profile_id, company_key)
    return store.set_discovered_status(user.profile_id, company_key, "ignored", note="Ignored by you") or company


@app.post("/api/discovered/{company_key}/restore")
def restore_company(company_key: str, user: User = Depends(current_user)) -> DiscoveredCompany:
    company = _discovered_or_404(user.profile_id, company_key)
    if company.status == "watched":
        return company
    return store.set_discovered_status(user.profile_id, company_key, "active") or company


# ------------------------------------------------------------------- inbox

@app.get("/api/inbox")
def list_inbox(
    status: str = Query(default="recent", pattern="^(review|recent|all)$"),
    user: User = Depends(current_user),
) -> list[MailItem]:
    """review: waiting for you. recent: everything the processor kept (not ignored or dismissed)."""
    if status == "review":
        return store.list_mail(user.profile_id, "review")
    items = store.list_mail(user.profile_id, limit=100)
    if status == "recent":
        items = [m for m in items if m.status in ("review", "applied")]
    return items


def _mail_or_404(profile_id: str, mail_id: str) -> MailItem:
    item = store.get_mail(profile_id, mail_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Email not found")
    return item


@app.post("/api/inbox/{mail_id}/accept")
def accept_mail(mail_id: str, user: User = Depends(current_user)) -> MailItem:
    """Does what the email suggests: moves the matched application, or adds a new one to the pipeline."""
    item = _mail_or_404(user.profile_id, mail_id)
    if item.status != "review":
        raise HTTPException(status_code=409, detail="This email has already been handled")
    app_item = store.get_application(user.profile_id, item.appId) if item.appId else None
    if app_item is not None:
        if item.stage:
            store.update_application(
                user.profile_id, app_item.appId,
                ApplicationInput(company=app_item.company, title=app_item.title, url=app_item.url,
                                 stage=item.stage, notes=app_item.notes),
                source="email",
            )
    else:
        try:
            created = store.create_application(
                user.profile_id,
                ApplicationInput(company=(item.company or "Unknown company")[:120],
                                 title=(item.jobTitle or "Role from email")[:160], stage=item.stage or "saved"),
                source="email",
            )
        except store.ApplicationLimitReached as error:
            raise HTTPException(status_code=409, detail=str(error))
        item = item.model_copy(update={"appId": created.appId})
    item = item.model_copy(update={"status": "applied", "note": "Accepted by you."})
    store.put_mail(user.profile_id, item)
    moved = store.get_application(user.profile_id, item.appId) if item.appId else None
    if moved is not None:
        briefs.auto_start(user.profile_id, moved)
    return item


@app.post("/api/inbox/{mail_id}/dismiss")
def dismiss_mail(mail_id: str, user: User = Depends(current_user)) -> MailItem:
    item = _mail_or_404(user.profile_id, mail_id)
    item = item.model_copy(update={"status": "dismissed"})
    store.put_mail(user.profile_id, item)
    return item


# ------------------------------------------------------------------ briefs

@app.get("/api/briefs")
def list_briefs(user: User = Depends(current_user)) -> list[Brief]:
    return store.list_briefs(user.profile_id)


@app.get("/api/briefs/{brief_id}")
def get_brief(brief_id: str, user: User = Depends(current_user)) -> Brief:
    item = store.get_brief(user.profile_id, brief_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Brief not found")
    return item


@app.post("/api/briefs", status_code=202)
def start_brief(data: BriefRequest, user: User = Depends(current_user)) -> Brief:
    # Briefs call Tavily and Bedrock, so the shared demo profile cannot start them.
    if user.profile_id != settings().default_profile:
        raise HTTPException(status_code=403, detail="Briefs are disabled for the demo profile")
    try:
        return briefs.start(user.profile_id, data.company, data.role, data.appId)
    except briefs.BriefAlreadyRunning:
        raise HTTPException(status_code=409, detail=f"A brief for {data.company} is already running")
    except store.BriefLimitReached as error:
        raise HTTPException(status_code=409, detail=str(error))


@app.delete("/api/briefs/{brief_id}", status_code=204)
def delete_brief(brief_id: str, user: User = Depends(current_user)) -> Response:
    if not store.delete_brief(user.profile_id, brief_id):
        raise HTTPException(status_code=404, detail="Brief not found")
    return Response(status_code=204)


# --------------------------------------------------------------- try a posting

TRIES_PER_DAY = 20


@app.post("/api/try")
def try_posting(data: TryRequest, user: User = Depends(current_user)) -> dict:
    """Scores one posting without saving it. Costs about two cents of model time."""
    from datetime import datetime, timezone

    import boto3
    from botocore.config import Config

    from jobs import tryit

    if user.profile_id != settings().default_profile:
        raise HTTPException(status_code=403, detail="Trying postings is disabled for the demo profile")
    if spend.remaining_micros(user.profile_id) == 0:
        raise HTTPException(status_code=429, detail="This month's model budget is used up")
    day = datetime.now(timezone.utc).strftime("try-%Y-%m-%d")
    if store.add_usage(user.profile_id, day) > TRIES_PER_DAY:
        raise HTTPException(status_code=429, detail=f"You can try {TRIES_PER_DAY} postings a day")
    client = boto3.client("bedrock-runtime", config=Config(retries={"max_attempts": 3, "mode": "adaptive"}, read_timeout=60))
    try:
        return tryit.run(user.profile_id, data, client, os.environ["BEDROCK_MODEL_ID"])
    except tryit.TryError as error:
        raise HTTPException(status_code=422, detail=str(error))


# ---------------------------------------------------------------- examples

EXAMPLE_CALLS_PER_DAY = 150


def _bedrock_client():
    import boto3
    from botocore.config import Config

    return boto3.client("bedrock-runtime", config=Config(retries={"max_attempts": 3, "mode": "adaptive"}, read_timeout=60))


def _example_guard(user: User) -> None:
    """Adding and rescoring call the model, so the shared demo profile cannot, and the budget and a daily cap apply."""
    from datetime import datetime, timezone

    if user.profile_id != settings().default_profile:
        raise HTTPException(status_code=403, detail="Examples are disabled for the demo profile")
    if spend.remaining_micros(user.profile_id) == 0:
        raise HTTPException(status_code=429, detail="This month's model budget is used up")
    day = datetime.now(timezone.utc).strftime("example-%Y-%m-%d")
    if store.add_usage(user.profile_id, day) > EXAMPLE_CALLS_PER_DAY:
        raise HTTPException(status_code=429, detail=f"You can score {EXAMPLE_CALLS_PER_DAY} examples a day")


def _example_or_404(profile_id: str, eid: str) -> Example:
    example = store.get_example(profile_id, eid)
    if example is None:
        raise HTTPException(status_code=404, detail="Example not found")
    return example


def _public_example(example: Example) -> Example:
    """The kept posting text is only needed for rescoring, so responses carry its length instead."""
    return example.model_copy(update={"text": "", "textLength": len(example.text)})


@app.get("/api/examples")
def list_examples(user: User = Depends(current_user)) -> list[Example]:
    return [_public_example(e) for e in store.list_examples(user.profile_id)]


@app.post("/api/examples", status_code=201)
def create_example(data: ExampleCreate, user: User = Depends(current_user)) -> Example:
    from jobs import examples, tryit

    _example_guard(user)
    if len(store.list_examples(user.profile_id)) >= store.MAX_EXAMPLES:
        raise HTTPException(status_code=409, detail=f"You can keep {store.MAX_EXAMPLES} examples; delete some first")
    try:
        saved = examples.add(user.profile_id, data, _bedrock_client(), os.environ["BEDROCK_MODEL_ID"])
    except tryit.TryError as error:
        raise HTTPException(status_code=422, detail=str(error))
    return _public_example(saved)


@app.put("/api/examples/{example_id}")
def update_example(example_id: str, data: ExampleUpdate, user: User = Depends(current_user)) -> Example:
    example = _example_or_404(user.profile_id, example_id)
    saved = example.model_copy(update={"yourScore": data.yourScore, "pros": data.pros, "cons": data.cons, "note": data.note})
    store.put_example(user.profile_id, saved)
    return _public_example(saved)


@app.post("/api/examples/{example_id}/rescore")
def rescore_example(example_id: str, user: User = Depends(current_user)) -> Example:
    from jobs import examples, tryit

    example = _example_or_404(user.profile_id, example_id)
    _example_guard(user)
    try:
        saved = examples.rescore(user.profile_id, example, _bedrock_client(), os.environ["BEDROCK_MODEL_ID"])
    except tryit.TryError as error:
        raise HTTPException(status_code=422, detail=str(error))
    return _public_example(saved)


@app.delete("/api/examples/{example_id}", status_code=204)
def delete_example(example_id: str, user: User = Depends(current_user)) -> Response:
    if not store.delete_example(user.profile_id, example_id):
        raise HTTPException(status_code=404, detail="Example not found")
    return Response(status_code=204)


# ----------------------------------------------------------------- outreach

@app.get("/api/outreach")
def list_outreach(handled: str = "all", user: User = Depends(current_user)) -> list[Outreach]:
    if handled not in ("all", "new", "contacted", "skipped"):
        raise HTTPException(status_code=422, detail="handled must be all, new, contacted or skipped")
    return store.list_outreach(user.profile_id, None if handled == "all" else handled)


@app.get("/api/outreach/{outreach_id}")
def get_outreach(outreach_id: str, user: User = Depends(current_user)) -> Outreach:
    item = store.get_outreach(user.profile_id, outreach_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Outreach not found")
    return item


@app.post("/api/outreach", status_code=202)
def start_outreach(data: OutreachStart, user: User = Depends(current_user)) -> Outreach:
    # Outreach calls Hunter, Tavily and Bedrock, so the shared demo profile cannot start it.
    if user.profile_id != settings().default_profile:
        raise HTTPException(status_code=403, detail="Outreach is disabled for the demo profile")
    posting = store.get_posting(user.profile_id, data.postingKey)
    if posting is None:
        raise HTTPException(status_code=404, detail="Posting not found")
    try:
        return outreach_start.start_one(user.profile_id, posting)
    except outreach_start.OutreachAlreadyRunning:
        raise HTTPException(status_code=409, detail=f"Outreach for {posting.company} is already running")


@app.post("/api/outreach/sweep", status_code=202)
def sweep_outreach(user: User = Depends(current_user)) -> dict:
    """Drafts for every role at or above your outreach score that has none yet."""
    if user.profile_id != settings().default_profile:
        raise HTTPException(status_code=403, detail="Outreach is disabled for the demo profile")
    outreach_start.start_sweep(user.profile_id)
    return {"started": True}


@app.patch("/api/outreach/{outreach_id}")
def update_outreach(outreach_id: str, data: OutreachUpdate, user: User = Depends(current_user)) -> Outreach:
    item = store.get_outreach(user.profile_id, outreach_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Outreach not found")
    updated = item.model_copy(update={"handled": data.handled})
    store.put_outreach(user.profile_id, updated)
    return updated
