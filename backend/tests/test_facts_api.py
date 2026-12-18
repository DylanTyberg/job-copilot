from app import store

from .conftest import FACT


def create(client, auth, **overrides):
    response = client.post("/api/facts", json={**FACT, **overrides}, headers=auth())
    assert response.status_code == 201, response.text
    return response.json()


def test_create_normalizes_tags_and_generates_id(client, auth):
    fact = create(client, auth)
    assert fact["factId"].startswith("f_")
    assert fact["tags"] == ["aws", "dynamodb"]
    assert fact["createdAt"] == fact["updatedAt"]


def test_get_update_delete_round_trip(client, auth):
    fact = create(client, auth)
    fact_id = fact["factId"]

    assert client.get(f"/api/facts/{fact_id}", headers=auth()).json()["title"] == "Cut API latency"

    updated = client.put(
        f"/api/facts/{fact_id}", json={**FACT, "title": "Cut checkout latency"}, headers=auth()
    ).json()
    assert updated["title"] == "Cut checkout latency"
    assert updated["createdAt"] == fact["createdAt"]

    assert client.delete(f"/api/facts/{fact_id}", headers=auth()).status_code == 204
    assert client.get(f"/api/facts/{fact_id}", headers=auth()).status_code == 404
    assert client.delete(f"/api/facts/{fact_id}", headers=auth()).status_code == 404


def test_update_missing_fact_is_404(client, auth):
    assert client.put("/api/facts/f_nope", json=FACT, headers=auth()).status_code == 404


def test_validation_errors(client, auth):
    assert client.post("/api/facts", json={**FACT, "startDate": "March 2023"}, headers=auth()).status_code == 422
    assert client.post("/api/facts", json={**FACT, "type": "hobby"}, headers=auth()).status_code == 422
    assert client.post("/api/facts", json={**FACT, "title": "  "}, headers=auth()).status_code == 422
    assert client.post("/api/facts", json={**FACT, "tags": ["x" * 41]}, headers=auth()).status_code == 422


def test_list_filters_by_type_and_tag(client, auth):
    create(client, auth)
    create(client, auth, type="skill", title="Python", text="Writes Python daily.", tags=["python"])
    all_facts = client.get("/api/facts", headers=auth()).json()
    assert len(all_facts) == 2
    assert [f["title"] for f in client.get("/api/facts?type=skill", headers=auth()).json()] == ["Python"]
    assert [f["title"] for f in client.get("/api/facts?tag=AWS", headers=auth()).json()] == ["Cut API latency"]


def test_search_ranks_title_matches_above_details(client, auth):
    create(client, auth, title="Kubernetes migration", text="Moved services.", details="", tags=[])
    create(client, auth, title="Cost work", text="Saved money.", details="Used kubernetes briefly.", tags=[])
    results = client.get("/api/facts?q=kubernetes", headers=auth()).json()
    assert [f["title"] for f in results] == ["Kubernetes migration", "Cost work"]


def test_search_ignores_facts_with_no_match(client, auth):
    create(client, auth)
    assert client.get("/api/facts?q=golang", headers=auth()).json() == []


def test_profiles_are_isolated(client, auth):
    create(client, auth)
    demo_view = client.get("/api/facts", headers=auth(groups=("demo",))).json()
    assert demo_view == []


def test_fact_limit(client, auth, monkeypatch):
    monkeypatch.setattr(store, "MAX_FACTS", 2)
    create(client, auth, title="One")
    create(client, auth, title="Two")
    response = client.post("/api/facts", json={**FACT, "title": "Three"}, headers=auth())
    assert response.status_code == 409


def test_preferences_default_and_round_trip(client, auth):
    assert client.get("/api/preferences", headers=auth()).json()["targetRoles"] == []

    prefs = {
        "targetRoles": ["Cloud engineer", "Platform engineer"],
        "locations": ["Remote (US)"],
        "remotePreference": "remote",
        "minSalary": 150000,
        "dealBreakers": ["On-call every week"],
        "avoidTitleWords": ["senior", "staff"],
        "discoveryKeywords": ["startup"],
        "maxYearsExperience": 3,
        "maxPostingAgeDays": 7,
        "watchlist": [{"name": "Stripe", "ats": "greenhouse", "boardToken": "stripe"}],
        "notes": "Prefer smaller teams",
    }
    assert client.put("/api/preferences", json=prefs, headers=auth()).status_code == 200
    saved = client.get("/api/preferences", headers=auth()).json()
    assert saved == prefs


def test_preferences_validation(client, auth):
    assert client.put("/api/preferences", json={"remotePreference": "sometimes"}, headers=auth()).status_code == 422
    assert client.put("/api/preferences", json={"minSalary": -5}, headers=auth()).status_code == 422
