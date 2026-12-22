import pytest

from app import api, store
from app.models import FactInput, Preferences
from jobs import ats, tryit

from .test_scout import FakeBedrock

TEXT = "Software Engineer in New York. Build things on AWS with a small team. " * 3


@pytest.fixture
def setup(monkeypatch):
    fact = store.create_fact("me", FactInput(type="project", title="Serverless apps", tags=["aws"], text="Built serverless AWS apps."))
    store.put_preferences("me", Preferences(targetRoles=["Software Engineer"], locations=["New York, NY"],
                                            avoidTitleWords=["senior"], mustHave=["aws"]))
    fake = FakeBedrock(fact.factId)
    monkeypatch.setattr(api, "_bedrock_client", lambda: fake)
    monkeypatch.setattr(tryit, "fetch_page_text", lambda url: TEXT)
    return fake


def add(client, auth, **body):
    return client.post("/api/examples", json={"text": TEXT, "title": "Software Engineer", "company": "Acme",
                                             "yourScore": 85, **body}, headers=auth())


def test_adding_an_example_keeps_your_score_and_gets_the_models(client, auth, setup):
    r = add(client, auth, note="Small team, AWS")
    assert r.status_code == 201
    e = r.json()
    assert e["yourScore"] == 85 and e["modelScore"] == 62 and e["note"] == "Small team, AWS"
    assert e["company"] == "Acme" and e["text"] == ""            # the posting text is not sent back
    assert e["modelReasons"][0]["text"] and e["wouldBeSkipped"] == []
    assert store.list_examples("me")[0].text.startswith("Software Engineer in New York")   # but it is kept
    assert store.list_postings("me") == []                  # examples are not roles


def test_the_same_posting_cannot_be_added_twice(client, auth, setup):
    assert add(client, auth).status_code == 201
    again = add(client, auth)
    assert again.status_code == 422 and "already" in again.json()["detail"]


def test_it_shows_which_free_filters_would_have_dropped_a_good_example(client, auth, setup):
    e = add(client, auth, title="Member of Mystery Staff", yourScore=90).json()
    assert any("target roles" in w for w in e["wouldBeSkipped"])


def test_lists_carry_the_text_length_not_the_text(client, auth, setup):
    assert add(client, auth).status_code == 201
    listed = client.get("/api/examples", headers=auth()).json()
    assert listed[0]["text"] == "" and listed[0]["textLength"] == len(TEXT.strip())


def test_pros_and_cons_are_cleaned_saved_and_editable(client, auth, setup):
    r = add(client, auth, pros=["  + Small team ", "AWS stack", "AWS stack", "", "- Junior friendly"] + [f"p{i}" for i in range(10)],
            cons=["• Onsite five days", "x" * 400])
    assert r.status_code == 201
    e = r.json()
    assert e["pros"][:3] == ["Small team", "AWS stack", "Junior friendly"] and len(e["pros"]) == 8
    assert e["cons"][0] == "Onsite five days" and len(e["cons"][1]) == 160
    assert store.list_examples("me")[0].pros == e["pros"]
    updated = client.put(f"/api/examples/{e['exampleId']}", json={"yourScore": 60, "pros": ["Good pay"], "cons": [], "note": ""}, headers=auth())
    assert updated.status_code == 200 and updated.json()["pros"] == ["Good pay"] and updated.json()["cons"] == []
    assert client.get("/api/examples", headers=auth()).json()[0]["pros"] == ["Good pay"]


def test_examples_saved_before_pros_and_cons_still_load(client, auth, setup):
    assert add(client, auth, note="Old style note").status_code == 201
    first = client.get("/api/examples", headers=auth()).json()[0]
    assert first["pros"] == [] and first["cons"] == [] and first["note"] == "Old style note"


def test_list_update_and_delete(client, auth, setup):
    eid = add(client, auth).json()["exampleId"]
    assert [x["exampleId"] for x in client.get("/api/examples", headers=auth()).json()] == [eid]
    r = client.put(f"/api/examples/{eid}", json={"yourScore": 20, "note": "Too senior"}, headers=auth())
    assert r.json()["yourScore"] == 20 and r.json()["modelScore"] == 62
    assert client.put(f"/api/examples/{eid}", json={"yourScore": 101}, headers=auth()).status_code == 422
    assert client.delete(f"/api/examples/{eid}", headers=auth()).status_code == 204
    assert client.delete(f"/api/examples/{eid}", headers=auth()).status_code == 404
    assert client.get("/api/examples", headers=auth()).json() == []


def test_rescore_uses_the_kept_text_and_current_preferences(client, auth, setup):
    eid = add(client, auth).json()["exampleId"]
    store.put_preferences("me", Preferences(targetRoles=["Designer"], locations=["Boston, MA"], broadTitles=False))
    setup.prompts.clear()
    r = client.post(f"/api/examples/{eid}/rescore", json={}, headers=auth())
    assert r.status_code == 200
    assert "Build things on AWS" in setup.prompts[0]                 # the kept text, no page fetch
    assert any("target roles" in w for w in r.json()["wouldBeSkipped"])  # judged by the new preferences
    assert client.post("/api/examples/nope/rescore", json={}, headers=auth()).status_code == 404


def test_a_posting_found_from_a_link_keeps_its_place_and_title(client, auth, setup, monkeypatch):
    job = ats.Job(key="greenhouse:acme:1", company="Acme", title="Software Engineer", url="https://b.example/1",
                  ats="greenhouse", location="New York, NY", description="Build things on AWS.")
    monkeypatch.setattr(tryit, "find_job", lambda req, get=None, fetch=None: job)
    r = client.post("/api/examples", json={"url": "https://boards.greenhouse.io/acme/jobs/1", "yourScore": 70}, headers=auth())
    assert r.status_code == 201 and r.json()["title"] == "Software Engineer" and r.json()["location"] == "New York, NY"


def test_demo_profile_cannot_add_and_budget_and_daily_limit_apply(client, auth, setup, monkeypatch):
    assert add(client, auth).status_code == 201
    assert client.post("/api/examples", json={"text": TEXT, "yourScore": 50}, headers=auth(groups=("demo",))).status_code == 403
    monkeypatch.setattr(api, "EXAMPLE_CALLS_PER_DAY", 1)
    r = add(client, auth, title="Another", text=TEXT + " different")
    assert r.status_code == 429 and "a day" in r.json()["detail"]


def test_the_example_cap(client, auth, setup, monkeypatch):
    monkeypatch.setattr(store, "MAX_EXAMPLES", 1)
    assert add(client, auth).status_code == 201
    r = add(client, auth, text=TEXT + " other")
    assert r.status_code == 409


def test_scores_must_be_0_to_100(client, auth, setup):
    assert add(client, auth, yourScore=101).status_code == 422
    assert add(client, auth, yourScore=-1).status_code == 422
    assert client.post("/api/examples", json={"yourScore": 50}, headers=auth()).status_code == 422
