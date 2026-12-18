"""Agent API. CloudFront sends /api/* here. Every route except health needs a Cognito access token."""
from fastapi import Depends, FastAPI, HTTPException, Query, Response

from . import scan, store
from .auth import User, current_user
from .config import settings
from .models import (
    Application,
    ApplicationInput,
    DiscoveredCompany,
    Fact,
    FactInput,
    Posting,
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
def dismiss_posting(posting_key: str, user: User = Depends(current_user)) -> Posting:
    posting = _posting_or_404(user.profile_id, posting_key)
    if posting.status == "tracked":
        raise HTTPException(status_code=409, detail="Tracked roles are managed from the pipeline")
    return store.set_posting_status(user.profile_id, posting_key, "dismissed") or posting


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
    updated = store.update_application(user.profile_id, app_id, data)
    if updated is None:
        raise HTTPException(status_code=404, detail="Application not found")
    return updated


@app.delete("/api/applications/{app_id}", status_code=204)
def delete_application(app_id: str, user: User = Depends(current_user)) -> Response:
    if not store.delete_application(user.profile_id, app_id):
        raise HTTPException(status_code=404, detail="Application not found")
    return Response(status_code=204)


# -------------------------------------------------------------------- scan

@app.get("/api/scan")
def get_scan(user: User = Depends(current_user)) -> ScanStatus:
    return store.get_scan(user.profile_id)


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
        if len(prefs.watchlist) >= 100:
            raise HTTPException(status_code=409, detail="The watchlist is full (100 companies)")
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
