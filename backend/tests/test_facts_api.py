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
        "mustHave": ["TypeScript", "AWS"],
        "niceToHave": ["Docker"],
        "avoidKeywords": ["security clearance"],
        "profile": "New grad with serverless AWS and React projects.",
        "weights": {
            "titleBoosts": [{"word": "junior", "points": 40}, {"word": "contract", "points": -20}],
            "targetRole": 10, "mustHaveEach": 5, "mustHaveMax": 20, "niceToHaveEach": 1, "niceToHaveMax": 4,
            "posted2Days": 8, "posted4Days": 4, "watchlist": 3, "levelOpen": 30, "levelClosed": 15, "older60Days": 12, "older120Days": 25,
        },
        "watchlist": [{"name": "Stripe", "ats": "greenhouse", "boardToken": "stripe"}],
        "notes": "Prefer smaller teams",
        "outreachAuto": False, "outreachMinScore": 80, "outreachStyle": "Plain and warm.", "signature": "Best,\nPat",
        "broadTitles": False, "boardShare": 70, "alertShare": 20, "perCompany": 2, "levelCheck": False,
    }
    assert client.put("/api/preferences", json=prefs, headers=auth()).status_code == 200
    saved = client.get("/api/preferences", headers=auth()).json()
    assert saved == prefs


def test_new_preference_fields_default_sensibly(client, auth):
    saved = client.get("/api/preferences", headers=auth()).json()
    assert saved["mustHave"] == [] and saved["avoidKeywords"] == [] and saved["profile"] == ""
    boosts = {b["word"]: b["points"] for b in saved["weights"]["titleBoosts"]}
    assert boosts["junior"] == 30 and boosts["entry level"] == 30 and saved["weights"]["mustHaveMax"] == 24
    assert saved["levelCheck"] is True and saved["weights"]["levelOpen"] == 25 and saved["weights"]["levelClosed"] == 25
    assert saved["weights"]["older60Days"] == 10 and saved["weights"]["older120Days"] == 20
    # preferences saved before these fields existed still load
    store.put_preferences("me", store.get_preferences("me"))
    old = {"targetRoles": ["Engineer"]}
    assert client.put("/api/preferences", json=old, headers=auth()).status_code == 200


def test_preferences_validation(client, auth):
    assert client.put("/api/preferences", json={"weights": {"mustHaveEach": 500}}, headers=auth()).status_code == 422
    bad = {"weights": {"titleBoosts": [{"word": "junior", "points": 1000}]}}
    assert client.put("/api/preferences", json=bad, headers=auth()).status_code == 422
    assert client.put("/api/preferences", json={"remotePreference": "sometimes"}, headers=auth()).status_code == 422
    assert client.put("/api/preferences", json={"minSalary": -5}, headers=auth()).status_code == 422


def test_saved_preferences_without_an_alert_share_still_load_and_the_shares_never_pass_100():
    from app.models import Preferences
    old = Preferences.model_validate({"boardShare": 90})          # saved before alertShare existed
    assert old.boardShare == 90 and old.alertShare == 10
    assert Preferences().boardShare == 50 and Preferences().alertShare == 25
