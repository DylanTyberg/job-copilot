import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

from app import outreach_start, spend, store
from app.models import FactInput, Outreach, Posting, Preferences, Reason
from jobs import contacts as cf
from jobs import handlers, hunter, outreach, scout, tavily

NOW = datetime.now(timezone.utc)


def iso(days_ago=0):
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


BODY = (
    "I recently cut p95 latency by 40% on a checkout API running on AWS by moving the hot reads into DynamoDB "
    "with caching. That kind of backend performance work is what drew me to the Software Engineer role at Acme. "
    "I would love to understand how your team approaches reliability and latency as you grow, and whether the "
    "position is still open. Could you tell me the best next step, or point me to the right person for a "
    "fifteen minute conversation?"
)


@pytest.fixture
def fact():
    return store.create_fact("me", FactInput(type="project", title="Checkout API", text="Cut p95 latency by 40% on AWS.",
                                             tags=["AWS"]))


def posting(key="greenhouse:acme:1", company="Acme", title="Software Engineer", score=88, days=1, status="new", **kw):
    p = Posting(postingKey=key, company=company, title=title, url="https://boards.example/1", ats="greenhouse",
                score=score, firstSeenAt=iso(days), status=status, summary="Backend work on AWS.",
                reasons=[Reason(text="Built AWS services.", factIds=[])], **kw)
    store.put_posting("me", p)
    return p


def person(name="Jane Doe", title="Technical Recruiter", email="jane@acme.com", kind="recruiter", **kw):
    return {"name": name, "title": title, "kind": kind, "email": email, "emailConfidence": 91,
            "emailVerified": True, "profileUrl": "", "source": "hunter", "sourceUrl": "", **kw}


def draft(fact, index=0, body=BODY, **kw):
    return {"contactIndex": index, "subject": "Software Engineer at Acme", "body": body,
            "linkedinNote": "Hi, I cut API latency by 40% on AWS and would love to connect about the engineering team.",
            "factIds": [fact.factId], "angle": "latency win", **kw}


class Writer:
    """A fake Bedrock that returns scripted drafts, one reply per call (the last repeats)."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts = []

    def converse(self, **kwargs):
        self.prompts.append(kwargs["messages"][0]["content"][0]["text"])
        reply = self.replies[min(len(self.prompts) - 1, len(self.replies) - 1)]
        return {"output": {"message": {"content": [{"toolUse": {"name": outreach.TOOL_NAME, "input": {"drafts": reply}}}]}},
                "usage": {"inputTokens": 2000, "outputTokens": 600}}


def hunter_reply(*emails):
    return lambda url, headers: {"data": {"domain": "acme.com", "emails": list(emails)}}


RECRUITER = {"value": "jane@acme.com", "first_name": "Jane", "last_name": "Doe", "position": "Technical Recruiter",
             "confidence": 91, "verification": {"status": "valid"}, "linkedin": "https://www.linkedin.com/in/jane-doe-1",
             "sources": [{"uri": "https://acme.com/team"}]}
MANAGER = {"value": "sam@acme.com", "first_name": "Sam", "last_name": "Lee", "position": "Engineering Manager, Platform",
           "confidence": 80, "verification": {"status": "accepted_all"}}


# ------------------------------------------------------------------ hunter

def test_hunter_puts_the_key_in_a_header_and_caps_the_page_size():
    seen = {}

    def get(url, headers):
        seen.update(url=url, headers=headers)
        return {"data": {"emails": []}}

    hunter.domain_search("secret", "Acme Inc", department="hr,it", limit=50, get=get)
    assert seen["headers"]["X-API-KEY"] == "secret" and "secret" not in seen["url"]
    assert "company=Acme+Inc" in seen["url"] and "limit=10" in seen["url"] and "department=hr%2Cit" in seen["url"]


@pytest.mark.parametrize("code,kind", [(401, hunter.HunterError), (429, hunter.HunterQuota), (403, hunter.HunterError),
                                        (400, hunter.HunterBadParams), (500, hunter.HunterError)])
def test_hunter_errors_become_readable_errors(monkeypatch, code, kind):
    def boom(request, timeout=0):
        raise urllib.error.HTTPError(request.full_url, code, "x", {}, None)

    monkeypatch.setattr(hunter.urllib.request, "urlopen", boom)
    with pytest.raises(kind) as caught:
        hunter._get("https://api.hunter.io/v2/domain-search", {"X-API-KEY": "key-12345"})
    assert "key-12345" not in str(caught.value) and str(caught.value)


# --------------------------------------------------------------- contacts

@pytest.mark.parametrize("title,kind", [
    ("Senior Technical Recruiter", "recruiter"), ("Talent Acquisition Partner", "recruiter"),
    ("Engineering Manager, Platform", "hiring_manager"), ("Manager of Engineering", "hiring_manager"),
    ("VP of Engineering", "leader"), ("Head of Technology", "leader"), ("Co-Founder", "leader"),
    ("Software Engineer", "engineer"), ("Account Executive", "other"), ("Director of Sales", "other"),
])
def test_titles_are_classified_by_plain_rules(title, kind):
    assert cf.classify(title) == kind


def test_hunter_results_are_checked_and_ranked():
    bad = [
        {**RECRUITER, "value": "not-an-email"},
        {**RECRUITER, "value": "x@acme.com", "verification": {"status": "invalid"}},
        {**RECRUITER, "value": "y@acme.com", "first_name": ""},
        {**RECRUITER, "value": "z@acme.com", "position": "Account Executive"},
    ]
    engineer = {**MANAGER, "value": "e@acme.com", "first_name": "Eve", "position": "Software Engineer"}
    parsed = cf.from_hunter({"emails": [engineer, MANAGER, *bad, RECRUITER, "junk", None]})
    ranked = cf.rank(parsed)
    assert [c["name"] for c in ranked] == ["Jane Doe", "Sam Lee", "Eve Lee"]  # recruiter, manager, engineer; sales dropped
    jane = ranked[0]
    assert jane["emailVerified"] is True and jane["profileUrl"].startswith("https://www.linkedin.com/in/")
    assert jane["sourceUrl"] == "https://acme.com/team"


def test_web_profiles_need_a_name_a_title_and_the_company():
    results = [
        {"url": "https://www.linkedin.com/in/jane-doe-1", "title": "Jane Doe - Technical Recruiter - Acme Corp | LinkedIn"},
        {"url": "https://www.linkedin.com/in/someone", "title": "Someone - Recruiter - Other Co | LinkedIn"},  # wrong company
        {"url": "https://www.linkedin.com/in/x", "title": "Technical Recruiter - Acme | LinkedIn"},  # no name
        {"url": "https://example.com/in/jane", "title": "Jane Doe - Technical Recruiter - Acme"},  # not a profile
        {"url": "javascript:alert(1)", "title": "A B - Recruiter - Acme"},
    ]
    found = cf.from_web(results, "Acme")
    assert [(c["name"], c["title"], c["email"]) for c in found] == [("Jane Doe", "Technical Recruiter", "")]
    assert found[0]["source"] == "web" and found[0]["profileUrl"].startswith("https://")


def find(company="Acme", **kw):
    args = dict(hunter_key="h", search_key="s", hunter_calls_left=10, search_credits_left=100,
                hunter_get=hunter_reply(RECRUITER, MANAGER), search_post=None)
    args.update(kw)
    return cf.find("me", company, **args)


def test_hunter_is_used_first_counted_and_cached_per_company():
    calls = []
    first = find(on_hunter_call=lambda: calls.append(1))
    assert first.source == "hunter" and [c["kind"] for c in first.contacts] == ["recruiter", "hiring_manager"]
    second = find("ACME, Inc.", hunter_get=lambda *a: pytest.fail("cached"), on_hunter_call=lambda: calls.append(1))
    assert second.cached and second.contacts == first.contacts and calls == [1]


def test_the_web_is_the_fallback_when_hunter_has_nothing_and_search_is_counted():
    page = {"results": [{"url": "https://www.linkedin.com/in/jane-doe-1", "title": "Jane Doe - Technical Recruiter - Acme | LinkedIn"}]}
    made, queries = [], []

    def post(url, headers, body):
        queries.append(body)
        return page

    found = find(hunter_get=hunter_reply(), search_post=post, on_search=made.append)
    assert found.source == "web" and found.contacts[0]["email"] == ""
    assert made == [2] and all(q["include_domains"] == ["linkedin.com"] for q in queries)
    assert any("no hiring-related" in w for w in found.warnings)


def test_without_keys_nothing_is_looked_up_and_nothing_is_cached():
    found = find(hunter_key="", search_key="")
    assert found.contacts == [] and found.source == "none"
    assert any("Hunter is off" in w for w in found.warnings) and any("Web search is off" in w for w in found.warnings)
    assert store.get_contacts_cache("me", "acme") is None


def test_the_hunter_cap_is_respected_and_the_web_still_runs():
    found = find(hunter_calls_left=0, hunter_get=lambda *a: pytest.fail("over the cap"),
                 search_post=lambda *a: {"results": []})
    assert any("call cap" in w for w in found.warnings)


def test_bad_filters_are_retried_without_them_and_hunter_errors_fall_back_to_the_web():
    urls = []

    def get(url, headers):
        urls.append(url)
        if "department" in url:
            raise hunter.HunterBadParams("bad")
        return {"data": {"emails": [RECRUITER]}}

    assert find(hunter_get=get).source == "hunter" and len(urls) == 2

    def down(url, headers):
        raise hunter.HunterError("Hunter rejected the API key")

    found = find("Other Co", hunter_get=down, search_post=lambda *a: {"results": []})
    assert any("rejected" in w for w in found.warnings) and found.source == "none"


def test_a_result_made_without_hunter_is_retried_once_hunter_is_available():
    find(hunter_key="", search_post=lambda *a: {"results": []})  # web only: searched, so cached without hunterTried
    assert store.get_contacts_cache("me", "acme")["hunterTried"] is False
    again = find()
    assert again.source == "hunter" and not again.cached
    assert store.get_contacts_cache("me", "acme")["hunterTried"] is True


# ------------------------------------------------------------ the checks

def run_checks(raw, people=None, facts=(), prefs=None, title="Software Engineer"):
    p = Posting(postingKey="k", company="Acme", title=title, url="https://x.example", ats="x", score=90, firstSeenAt=iso())
    return outreach.check_drafts({"drafts": raw}, people if people is not None else [person()], list(facts), p,
                                 prefs or Preferences())


def test_a_good_draft_gets_a_greeting_and_the_signature(fact):
    prefs = Preferences(signature="Thanks,\nPat Example")
    kept, feedback, warnings = run_checks([draft(fact)], facts=[fact], prefs=prefs)
    assert feedback == [] and len(kept) == 1
    d = kept[0]
    assert d["body"].startswith("Hi Jane,\n\n") and d["body"].endswith("\n\nThanks,\nPat Example")
    assert d["contactName"] == "Jane Doe" and d["email"] == "jane@acme.com" and d["linkedinNote"]
    # no signature set: a bare closing, never an invented name
    kept, _, _ = run_checks([draft(fact)], facts=[fact])
    assert kept[0]["body"].endswith("\n\nBest,")


@pytest.mark.parametrize("change,message", [
    ({"body": BODY.replace("40%", "45%")}, "figures not found"),
    ({"body": BODY + " See https://me.example/work"}, "links"),
    ({"body": BODY + " Write to me at pat@example.com"}, "links"),
    ({"body": BODY + " Visit mysite.io"}, "links"),
    ({"body": "[Name], " + BODY}, "placeholders"),
    ({"body": BODY + " I applied last week."}, "applied"),
    ({"body": BODY + " My resume is attached."}, "applied or attached"),
    ({"body": "Too short."}, "words"),
    ({"body": BODY * 3}, "words"),
    ({"subject": ""}, "subject"),
    ({"subject": "x" * 120}, "subject"),
    ({"factIds": []}, "cite"),
    ({"factIds": ["nope"]}, "cite"),
    ({"contactIndex": 5}, "contactIndex"),
    ({"contactIndex": -1}, "contactIndex"),
])
def test_drafts_that_break_a_rule_are_rejected_with_the_reason(fact, change, message):
    kept, feedback, _ = run_checks([draft(fact, **change)], facts=[fact])
    assert kept == [] and message in feedback[0]


def test_a_year_in_the_job_title_is_an_allowed_figure(fact):
    body = BODY.replace("Software Engineer role", "Software Engineer 2 role")
    kept, _, _ = run_checks([draft(fact, body=body)], facts=[fact], title="Software Engineer 2")
    assert len(kept) == 1


def test_a_bad_linkedin_note_is_removed_but_the_email_stays(fact):
    kept, feedback, warnings = run_checks([draft(fact, linkedinNote="x" * 301)], facts=[fact])
    assert kept[0]["linkedinNote"] == "" and any("LinkedIn note" in w for w in warnings)
    kept, _, warnings = run_checks([draft(fact, linkedinNote="See https://x.example")], facts=[fact])
    assert kept[0]["linkedinNote"] == ""


def test_with_no_people_one_general_draft_is_allowed_and_a_duplicate_person_is_not(fact):
    kept, _, _ = run_checks([draft(fact, index=-1)], people=[], facts=[fact])
    assert kept[0]["contactName"] == "" and kept[0]["body"].startswith("Hello,")
    kept, feedback, warnings = run_checks([draft(fact), draft(fact)], facts=[fact])
    assert len(kept) == 1 and any("same person" in f for f in feedback) and any(w.startswith("Dropped") for w in warnings)


def test_only_facts_the_model_was_shown_can_be_cited(fact):
    other = store.create_fact("me", FactInput(type="skill", title="Rust", text="Writes Rust."))
    kept, feedback, _ = run_checks([draft(fact)], facts=[other])
    assert kept == [] and "cite" in feedback[0]


# ------------------------------------------------------------- the agent

def sweep(writer, **kw):
    args = dict(client=writer, model_id="m", hunter_key="h", search_key="s", hunter_get=hunter_reply(RECRUITER, MANAGER),
                search_post=lambda *a: {"results": []})
    args.update(kw)
    return outreach.sweep("me", **args)


def test_a_sweep_drafts_for_roles_at_or_above_the_score_and_saves_everything(fact):
    posting("a", score=75)
    posting("b", score=74)
    posting("c", score=95, status="tracked")
    posting("d", score=99, status="dismissed")
    posting("e", score=90, days=40)  # first seen too long ago
    writer = Writer([draft(fact, 0), draft(fact, 1)])
    result = sweep(writer)
    assert result["drafted"] == 2
    records = {r.postingKey: r for r in store.list_outreach("me")}
    assert set(records) == {"a", "c"}
    r = records["c"]
    assert r.status == "ready" and r.handled == "new" and r.contactSource == "hunter" and r.score == 95
    assert [d.contactName for d in r.drafts] == ["Jane Doe", "Sam Lee"] and r.drafts[0].email == "jane@acme.com"
    assert r.costMicros == 15_000 and store.usage("me", f"usd-{spend.month()}") == 2 * 15_000
    # the model saw the facts and the people, and did not see any other posting
    assert fact.factId in writer.prompts[0] and "0: Jane Doe, Technical Recruiter" in writer.prompts[0]
    # second sweep: nothing new to do and no more model calls
    calls = len(writer.prompts)
    assert sweep(writer)["drafted"] == 0 and len(writer.prompts) == calls


def test_goals_and_preferences_are_never_shown_to_the_drafting_model(fact):
    goal = store.create_fact("me", FactInput(type="goal", title="Mentorship", text="I want senior engineers to mentor me."))
    posting("a", score=90)
    store.put_posting("me", store.get_posting("me", "a").model_copy(update={"reasons": [Reason(text="Fits your goal.", factIds=[goal.factId])]}))
    writer = Writer([draft(fact, 0), draft(fact, 1)])
    sweep(writer)
    assert fact.factId in writer.prompts[0] and goal.factId not in writer.prompts[0]


def test_the_best_roles_go_first_and_a_run_has_a_cap(fact):
    for i, score in enumerate([80, 99, 90]):
        posting(f"p{i}", score=score)
    sweep(Writer([draft(fact, 0)]), max_items=2)
    assert {r.postingKey for r in store.list_outreach("me")} == {"p1", "p2"}  # 99 and 90, not 80


def test_the_threshold_comes_from_your_preferences(fact):
    posting("a", score=60)
    store.put_preferences("me", Preferences(outreachMinScore=60))
    assert sweep(Writer([draft(fact, 0)]))["drafted"] == 1


def test_automatic_outreach_can_be_switched_off_but_a_manual_sweep_still_works(fact):
    posting("a")
    store.put_preferences("me", Preferences(outreachAuto=False))
    assert sweep(Writer([draft(fact, 0)]))["drafted"] == 0
    assert sweep(Writer([draft(fact, 0)]), trigger="manual")["drafted"] == 1


def test_a_failed_draft_is_retried_with_the_reasons_and_then_passes(fact):
    posting("a")
    writer = Writer([draft(fact, 0, body=BODY.replace("40%", "45%"))], [draft(fact, 0)])
    assert sweep(writer)["drafted"] == 1
    assert len(writer.prompts) == 2 and "figures not found in the cited facts: 45" in writer.prompts[1]
    assert store.list_outreach("me")[0].costMicros == 2 * 15_000  # both calls are paid for


def test_after_two_bad_tries_the_record_fails_and_keeps_earlier_drafts(fact):
    posting("a")
    sweep(Writer([draft(fact, 0)]))
    earlier = store.list_outreach("me")[0]
    bad = Writer([draft(fact, 0, body="Too short.")])
    result = sweep(bad, posting_key="a", trigger="manual")
    assert result["drafted"] == 0 and len(bad.prompts) == 2
    after = store.list_outreach("me")[0]
    assert after.status == "failed" and "did not pass the checks" in after.error and after.drafts == earlier.drafts


def test_failed_roles_are_retried_on_the_next_sweep_but_only_three_times(fact):
    posting("a")
    for _ in range(3):
        sweep(Writer([draft(fact, 0, body="Too short.")]))
    assert store.list_outreach("me")[0].attempts == 3
    fine = Writer([draft(fact, 0)])
    assert sweep(fine)["drafted"] == 0 and fine.prompts == []


def test_one_posting_can_be_drafted_on_demand_even_below_the_score(fact):
    posting("low", score=40)
    assert sweep(Writer([draft(fact, 0)]), posting_key="low", trigger="manual")["drafted"] == 1


def test_an_empty_fact_bank_fails_clearly_without_calling_the_model():
    posting("a")
    writer = Writer([])
    result = sweep(writer)
    assert result["drafted"] == 0 and writer.prompts == []
    assert "fact bank is empty" in store.list_outreach("me")[0].error


def test_the_monthly_model_budget_stops_drafting(fact, monkeypatch):
    monkeypatch.setenv("MODEL_MONTHLY_BUDGET_USD", "0.02")
    store.add_usage("me", f"usd-{spend.month()}", 15_000)  # $0.015 of $0.02 spent, less than a call needs
    posting("a")
    writer = Writer([draft(fact, 0)])
    result = sweep(writer)
    assert writer.prompts == [] and result["notes"]
    assert store.list_outreach("me")[0].status == "failed"


def test_a_digest_email_is_sent_after_a_scan_but_not_after_a_button_press(fact, monkeypatch):
    sent = []
    monkeypatch.setattr(outreach.notify, "alert", lambda *a: sent.append(a))
    posting("a")
    sweep(Writer([draft(fact, 0)]), trigger="manual")
    assert sent == []
    posting("b")
    sweep(Writer([draft(fact, 0)]), trigger="scan")
    assert len(sent) == 1 and "1 outreach draft ready" in sent[0][0] and "Jane Doe" in sent[0][1]


def test_the_model_cannot_choose_who_is_contacted(fact):
    posting("a")
    # The model asks for index 7 and for a person it made up: neither exists, so nothing is saved as a draft.
    writer = Writer([{**draft(fact, 7), "contactName": "Mallory", "email": "mallory@evil.example"}])
    sweep(writer)
    assert store.list_outreach("me")[0].drafts == []


def test_old_records_are_pruned_oldest_handled_first(fact, monkeypatch):
    monkeypatch.setattr(store, "MAX_OUTREACH", 2)
    for i in range(3):
        store.put_outreach("me", Outreach(outreachId=f"o{i}", postingKey=f"k{i}", company="A", title="T",
                                          requestedAt=f"2026-12-0{i + 1}T00:00:00Z", status="ready",
                                          handled="contacted" if i == 2 else "new"))
    assert store.prune_outreach("me") == 1
    assert {r.outreachId for r in store.list_outreach("me")} == {"o0", "o1"}  # the handled one went first


# ------------------------------------------------------------- the launcher

@pytest.fixture
def invoked(monkeypatch):
    calls = []
    monkeypatch.setattr(outreach_start, "_invoke", lambda payload: calls.append(payload))
    return calls


def test_after_a_scan_the_worker_is_started_only_when_configured_and_enabled(invoked, monkeypatch):
    assert outreach_start.after_scan("me") is False  # no function name set
    monkeypatch.setenv("OUTREACH_FUNCTION_NAME", "outreach-fn")
    assert outreach_start.after_scan("me") is True and invoked == [{"profileId": "me", "trigger": "scan"}]
    store.put_preferences("me", Preferences(outreachAuto=False))
    assert outreach_start.after_scan("me") is False and len(invoked) == 1


def test_after_scan_never_raises(monkeypatch):
    monkeypatch.setenv("OUTREACH_FUNCTION_NAME", "outreach-fn")
    monkeypatch.setattr(outreach_start, "_invoke", lambda p: (_ for _ in ()).throw(RuntimeError("down")))
    assert outreach_start.after_scan("me") is False


def test_a_finished_scan_starts_outreach(monkeypatch):
    called = []
    monkeypatch.setattr(scout.outreach_start, "after_scan", lambda profile: called.append(profile))
    store.put_preferences("me", Preferences())
    scout.run("me", get=lambda url: {"jobs": []}, client=object(), model_id="m", search_key=lambda: "")
    assert called == ["me"]


def test_the_worker_handler_passes_the_event_through(monkeypatch):
    seen = {}
    monkeypatch.setattr(outreach, "sweep", lambda profile, **kw: seen.update(profile=profile, **kw) or {"drafted": 0})

    class Ctx:
        def get_remaining_time_in_millis(self):
            return 600_000

    handlers.outreach({"profileId": "me", "postingKey": "k", "trigger": "manual"}, Ctx())
    assert seen["profile"] == "me" and seen["posting_key"] == "k" and seen["trigger"] == "manual"
    assert seen["seconds_left"]() == 600


# ---------------------------------------------------------------- the API

def test_outreach_api(client, auth, invoked):
    p = posting("a")
    r = client.post("/api/outreach", json={"postingKey": "a"}, headers=auth())
    assert r.status_code == 202 and r.json()["status"] == "running" and r.json()["score"] == 88
    assert invoked == [{"profileId": "me", "postingKey": "a", "trigger": "manual"}]
    assert client.post("/api/outreach", json={"postingKey": "a"}, headers=auth()).status_code == 409
    assert client.post("/api/outreach", json={"postingKey": "zzz"}, headers=auth()).status_code == 404
    oid = r.json()["outreachId"]
    assert client.get(f"/api/outreach/{oid}", headers=auth()).json()["company"] == "Acme"
    assert client.get("/api/outreach/nope", headers=auth()).status_code == 404
    assert len(client.get("/api/outreach", headers=auth()).json()) == 1
    assert client.get("/api/outreach?handled=contacted", headers=auth()).json() == []
    assert client.get("/api/outreach?handled=bogus", headers=auth()).status_code == 422

    done = client.patch(f"/api/outreach/{oid}", json={"handled": "contacted"}, headers=auth())
    assert done.json()["handled"] == "contacted"
    assert len(client.get("/api/outreach?handled=contacted", headers=auth()).json()) == 1
    assert client.patch(f"/api/outreach/{oid}", json={"handled": "sent"}, headers=auth()).status_code == 422

    assert client.post("/api/outreach/sweep", headers=auth()).json() == {"started": True}
    assert invoked[-1] == {"profileId": "me", "trigger": "manual"}


def test_the_demo_profile_cannot_start_outreach(client, auth, invoked):
    posting("a")
    demo = auth(groups=("demo",))
    assert client.post("/api/outreach", json={"postingKey": "a"}, headers=demo).status_code == 403
    assert client.post("/api/outreach/sweep", headers=demo).status_code == 403
    assert invoked == []


def test_a_worker_that_cannot_be_started_marks_the_record_failed(monkeypatch):
    monkeypatch.setattr(outreach_start, "_invoke", lambda p: (_ for _ in ()).throw(RuntimeError("down")))
    p = posting("a")
    with pytest.raises(RuntimeError):
        outreach_start.start_one("me", p)
    assert store.list_outreach("me")[0].status == "failed"


def test_new_preference_fields_have_safe_defaults_and_limits(client, auth):
    prefs = client.get("/api/preferences", headers=auth()).json()
    assert prefs["outreachAuto"] is True and prefs["outreachMinScore"] == 75 and prefs["signature"] == ""
    assert client.put("/api/preferences", json={**prefs, "outreachMinScore": 101}, headers=auth()).status_code == 422
    assert client.put("/api/preferences", json={**prefs, "signature": "x" * 301}, headers=auth()).status_code == 422
    ok = client.put("/api/preferences", json={**prefs, "outreachMinScore": 80, "signature": "Best,\nPat"}, headers=auth())
    assert ok.status_code == 200 and ok.json()["outreachMinScore"] == 80
