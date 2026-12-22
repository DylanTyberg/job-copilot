import pytest

from app import scan, store
from app.models import Posting


def posting(key="greenhouse:acme:1", score=80, **kw):
    return Posting(
        postingKey=key, company="Acme", title="Software Engineer", url="https://boards.example/1",
        ats="greenhouse", score=score, summary="Fits.", firstSeenAt="2026-12-01T00:00:00Z", **kw,
    )


def enc(key):
    return key  # ':' is legal in a path segment


def test_postings_are_listed_best_first_and_filtered_by_status(client, auth):
    store.put_posting("me", posting("greenhouse:a:1", 60))
    store.put_posting("me", posting("greenhouse:a:2", 95))
    store.put_posting("me", posting("greenhouse:a:3", 70, status="dismissed"))
    new = client.get("/api/postings", headers=auth()).json()
    assert [p["postingKey"] for p in new] == ["greenhouse:a:2", "greenhouse:a:1"]
    assert [p["postingKey"] for p in client.get("/api/postings?status=dismissed", headers=auth()).json()] == ["greenhouse:a:3"]
    assert len(client.get("/api/postings?status=all", headers=auth()).json()) == 3
    assert client.get("/api/postings?status=bogus", headers=auth()).status_code == 422


def test_dismiss_and_restore(client, auth):
    store.put_posting("me", posting())
    r = client.post("/api/postings/greenhouse:acme:1/dismiss", headers=auth())
    assert r.status_code == 200 and r.json()["status"] == "dismissed"
    assert client.get("/api/postings", headers=auth()).json() == []
    r = client.post("/api/postings/greenhouse:acme:1/restore", headers=auth())
    assert r.json()["status"] == "new"
    assert client.post("/api/postings/greenhouse:acme:9/dismiss", headers=auth()).status_code == 404


def test_track_creates_one_application_and_is_idempotent(client, auth):
    store.put_posting("me", posting())
    first = client.post("/api/postings/greenhouse:acme:1/track", headers=auth())
    assert first.status_code == 201
    app = first.json()
    assert app["stage"] == "saved" and app["company"] == "Acme" and app["postingKey"] == "greenhouse:acme:1"
    assert app["history"][0]["source"] == "scout"
    second = client.post("/api/postings/greenhouse:acme:1/track", headers=auth())
    assert second.json()["appId"] == app["appId"]
    assert len(client.get("/api/applications", headers=auth()).json()) == 1
    tracked = client.get("/api/postings?status=tracked", headers=auth()).json()
    assert tracked[0]["appId"] == app["appId"]
    # tracked roles cannot be dismissed from the roles list
    assert client.post("/api/postings/greenhouse:acme:1/dismiss", headers=auth()).status_code == 409


def test_application_crud_and_stage_history(client, auth):
    body = {"company": "Globex", "title": "Backend Engineer", "url": "https://globex.example/jobs/7", "stage": "applied"}
    created = client.post("/api/applications", json=body, headers=auth())
    assert created.status_code == 201
    app = created.json()
    assert [e["stage"] for e in app["history"]] == ["applied"]

    # editing notes does not add history; changing stage does
    r = client.put(f"/api/applications/{app['appId']}", json={**body, "notes": "Referred by Sam"}, headers=auth())
    assert r.json()["notes"] == "Referred by Sam" and len(r.json()["history"]) == 1
    r = client.put(f"/api/applications/{app['appId']}", json={**body, "stage": "screen"}, headers=auth())
    assert [e["stage"] for e in r.json()["history"]] == ["applied", "screen"]

    assert client.delete(f"/api/applications/{app['appId']}", headers=auth()).status_code == 204
    assert client.delete(f"/api/applications/{app['appId']}", headers=auth()).status_code == 404
    assert client.put("/api/applications/a_nope", json=body, headers=auth()).status_code == 404


@pytest.mark.parametrize("url", ["javascript:alert(1)", "ftp://x.test/a", "not a url"])
def test_application_urls_must_be_http(client, auth, url):
    r = client.post("/api/applications", json={"company": "A", "title": "B", "url": url}, headers=auth())
    assert r.status_code == 422


def test_application_validation(client, auth):
    assert client.post("/api/applications", json={"company": " ", "title": "B"}, headers=auth()).status_code == 422
    assert client.post("/api/applications", json={"company": "A", "title": "B", "stage": "hired"}, headers=auth()).status_code == 422


def test_profiles_are_isolated(client, auth):
    store.put_posting("me", posting())
    client.post("/api/applications", json={"company": "A", "title": "B"}, headers=auth())
    assert client.get("/api/postings", headers=auth(groups=("demo",))).json() == []
    assert client.get("/api/applications", headers=auth(groups=("demo",))).json() == []
    assert client.post("/api/postings/greenhouse:acme:1/track", headers=auth(groups=("demo",))).status_code == 404


def test_scan_starts_the_scout_once(client, auth, monkeypatch):
    invoked = []
    monkeypatch.setattr(scan, "_invoke", lambda profile_id: invoked.append(profile_id))
    assert client.get("/api/scan", headers=auth()).json()["state"] == "idle"
    r = client.post("/api/scan", headers=auth())
    assert r.status_code == 202 and r.json()["state"] == "running"
    assert invoked == ["me"]
    assert client.post("/api/scan", headers=auth()).status_code == 409
    assert invoked == ["me"]


def test_a_stale_running_scan_can_be_restarted(client, auth, monkeypatch):
    monkeypatch.setattr(scan, "_invoke", lambda profile_id: None)
    from app.models import ScanStatus

    store.put_scan("me", ScanStatus(state="running", startedAt="2020-01-01T00:00:00Z"))
    assert client.post("/api/scan", headers=auth()).status_code == 202


def test_demo_profile_cannot_scan(client, auth, monkeypatch):
    monkeypatch.setattr(scan, "_invoke", lambda profile_id: pytest.fail("must not invoke"))
    assert client.post("/api/scan", headers=auth(groups=("demo",))).status_code == 403


def test_failed_start_is_recorded(client, auth, monkeypatch):
    def boom(profile_id):
        raise RuntimeError("no permission")

    monkeypatch.setattr(scan, "_invoke", boom)
    with pytest.raises(RuntimeError):
        client.post("/api/scan", headers=auth())
    assert store.get_scan("me").state == "error"


# -------------------------------------------------------------- discovered

def disc(key="greenhouse:newco", status="active", name="NewCo"):
    from app.models import DiscoveredCompany

    ats, token = key.split(":")
    return DiscoveredCompany(companyKey=key, ats=ats, token=token, name=name, status=status,
                             firstSeenAt="2026-12-01T00:00:00Z", lastSeenAt="2026-12-01T00:00:00Z")


def test_discovered_companies_list_active_first(client, auth):
    store.put_discovered("me", disc("greenhouse:a", "ignored", "A"))
    store.put_discovered("me", disc("lever:b", "active", "B"))
    names = [c["name"] for c in client.get("/api/discovered", headers=auth()).json()]
    assert names == ["B", "A"]
    assert client.get("/api/discovered", headers=auth(groups=("demo",))).json() == []


def test_watching_a_company_adds_it_to_the_watchlist_once(client, auth):
    store.put_discovered("me", disc())
    r = client.post("/api/discovered/greenhouse:newco/watch", headers=auth())
    assert r.status_code == 200 and r.json()["status"] == "watched"
    client.post("/api/discovered/greenhouse:newco/watch", headers=auth())
    watchlist = client.get("/api/preferences", headers=auth()).json()["watchlist"]
    assert watchlist == [{"name": "NewCo", "ats": "greenhouse", "boardToken": "newco"}]
    # a watched company cannot be restored to "active" (it would be scanned twice)
    assert client.post("/api/discovered/greenhouse:newco/restore", headers=auth()).json()["status"] == "watched"


def test_ignoring_dismisses_its_new_roles_but_not_others(client, auth):
    store.put_discovered("me", disc())
    store.put_posting("me", posting("greenhouse:newco:1", 70, source="discovered", companyKey="greenhouse:newco"))
    store.put_posting("me", posting("greenhouse:newcorp:1", 70))  # a different board with a similar prefix
    store.put_posting("me", posting("greenhouse:acme:1", 80))
    r = client.post("/api/discovered/greenhouse:newco/ignore", headers=auth())
    assert r.json()["status"] == "ignored"
    left = [p["postingKey"] for p in client.get("/api/postings", headers=auth()).json()]
    assert sorted(left) == ["greenhouse:acme:1", "greenhouse:newcorp:1"]
    restored = client.post("/api/discovered/greenhouse:newco/restore", headers=auth())
    assert restored.json()["status"] == "active"


def test_unknown_discovered_company_is_404(client, auth):
    for action in ("watch", "ignore", "restore"):
        assert client.post(f"/api/discovered/lever:nope/{action}", headers=auth()).status_code == 404


def test_delete_posting_removes_tracked_role_its_application_and_drafts(client, auth):
    from app.models import Outreach

    store.put_posting("me", posting())
    store.put_posting("me", posting("greenhouse:acme:2"))
    app = client.post("/api/postings/greenhouse:acme:1/track", headers=auth()).json()
    store.put_outreach("me", Outreach(outreachId=store.outreach_id("greenhouse:acme:1"), postingKey="greenhouse:acme:1",
                                      company="Acme", title="T", requestedAt="2026-12-01T00:00:00Z", status="ready"))
    assert client.delete("/api/postings/greenhouse:acme:1", headers=auth()).status_code == 204
    assert [p["postingKey"] for p in client.get("/api/postings?status=all", headers=auth()).json()] == ["greenhouse:acme:2"]
    assert client.get("/api/applications", headers=auth()).json() == []
    assert store.list_outreach("me") == []
    assert app["appId"]
    assert client.delete("/api/postings/greenhouse:acme:1", headers=auth()).status_code == 404
