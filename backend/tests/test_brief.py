from datetime import datetime, timedelta, timezone

import pytest

from app import briefs, store
from app.models import ApplicationInput, Brief, FactInput
from jobs import brief as brief_job
from jobs import handlers, mailproc, tavily

from .test_mail import FakeBedrock as MailBedrock
from .test_mail import raw_email


def result(n, text, url=None, title=None):
    return {"title": title or f"Source {n}", "url": url or f"https://example.com/{n}", "content": text}


GOOD_RESULTS = [
    result(1, "Acme builds payment software for restaurants. Founded in 2016 and based in Austin."),
    result(2, "Acme raised a Series B of $40 million in 2023 led by Foo Capital."),
    result(3, "The Acme engineering blog describes a TypeScript and Postgres stack on AWS."),
    result(4, "Interview loop at Acme: recruiter call, a take-home, then four onsite rounds."),
    result(5, "Acme customers include small restaurant groups."),
]


class Search:
    """A fake Tavily. `pages` maps a word in the query to results; anything else returns `default`."""

    def __init__(self, default=None, pages=None, error=None):
        self.default = GOOD_RESULTS if default is None else default
        self.pages = pages or {}
        self.queries = []
        self.bodies = []
        self.error = error

    def __call__(self, url, headers, body):
        self.queries.append(body["query"])
        self.bodies.append(body)
        if self.error:
            raise self.error
        for word, found in self.pages.items():
            if word in body["query"]:
                return {"results": found}
        return {"results": self.default}


class Writer:
    """A fake Bedrock that returns one draft."""

    def __init__(self, **draft):
        self.draft = {"summary": "Acme makes payment software for restaurants.", **draft}
        self.prompts = []

    def converse(self, **kwargs):
        self.prompts.append(kwargs["messages"][0]["content"][0]["text"])
        return {"output": {"message": {"content": [{"toolUse": {"name": brief_job.TOOL_NAME, "input": self.draft}}]}}}


@pytest.fixture
def fact():
    return store.create_fact("me", FactInput(type="project", title="Checkout API", text="Cut p95 latency by 40% on AWS."))


@pytest.fixture
def started(monkeypatch):
    invoked = []
    monkeypatch.setattr(briefs, "_invoke", lambda profile, bid: invoked.append((profile, bid)))
    return invoked


def make(company="Acme", role="Backend Engineer", **kw):
    return briefs.start("me", company, role, **kw)


def run(writer, search=None, **kw):
    record = make(**kw)
    return brief_job.run("me", record.briefId, client=writer, model_id="m", search_key="key",
                         search_post=search or Search())


# -------------------------------------------------------------- happy path

def test_a_brief_is_written_from_sources_and_facts(fact, started):
    writer = Writer(
        product=[{"text": "Acme sells payment software to restaurants.", "sources": [1]}],
        news=[{"text": "Acme raised a $40 million Series B in 2023.", "sources": [2]}],
        engineering=[{"text": "The stack is TypeScript and Postgres on AWS.", "sources": [3]}],
        interviewProcess=[{"text": "A recruiter call, a take-home, then four onsite rounds.", "sources": [4]}],
        whyYouFit=[{"text": "You cut p95 latency by 40% on a checkout API.", "factIds": [fact.factId]}],
        gaps=["The fact bank does not show Postgres."],
        questionsToExpect=[{"question": "Tell us about a performance win.", "tip": "Use Checkout API."}],
        questionsToAsk=["How does the team handle on-call?"],
    )
    search = Search()
    b = run(writer, search)
    assert b.status == "ready" and b.error == "" and b.finishedAt
    assert b.summary.startswith("Acme makes payment")
    assert [p.sources for p in b.news] == [[2]] and b.whyYouFit[0].factIds == [fact.factId]
    assert [s.n for s in b.sources] == [1, 2, 3, 4]  # only sources that were cited are listed
    assert b.searches == 4 and len(search.queries) == 4
    assert store.search_credits_used("me", datetime.now(timezone.utc).strftime("%Y-%m")) == 4
    assert store.get_brief("me", "acme").status == "ready"
    # the model saw the numbered sources and the fact ids, and was told what the role is
    prompt = writer.prompts[0]
    assert "[1] Source 1" in prompt and fact.factId in prompt and "Role: Backend Engineer" in prompt


def test_goals_and_preferences_are_not_offered_as_fit_evidence(fact, started):
    goal = store.create_fact("me", FactInput(type="preference", title="Small team", text="I like teams under 30 people."))
    writer = Writer(whyYouFit=[{"text": "You like small teams.", "factIds": [goal.factId]}])
    b = run(writer, Search())
    assert goal.factId not in writer.prompts[0] and fact.factId in writer.prompts[0]
    assert goal.factId not in [i for p in b.whyYouFit for i in p.factIds]


def test_the_news_search_uses_the_news_topic_and_the_rest_do_not(started):
    search = Search()
    run(Writer(), search)
    topics = [b.get("topic") for b in search.bodies]
    assert topics.count("news") == 1 and topics.count(None) == 3
    assert all("include_domains" not in b for b in search.bodies)


# ------------------------------------------------------------ verification

def test_untraceable_statements_are_dropped_with_a_warning(fact, started):
    writer = Writer(
        summary="Acme was founded in 1999 and makes payment software.",   # 1999 is in no source
        product=[
            {"text": "Acme sells payment software to restaurants.", "sources": [1]},
            {"text": "Acme sells to banks.", "sources": []},                # cites nothing
            {"text": "Acme is huge.", "sources": [99]},                    # unknown source
        ],
        news=[{"text": "Acme raised $90 million in 2023.", "sources": [2]}],  # 90 is not in source 2
        whyYouFit=[
            {"text": "You cut p95 latency by 40%.", "factIds": [fact.factId]},
            {"text": "You led a team of 12.", "factIds": [fact.factId]},   # 12 is not in the fact
            {"text": "You know Rust.", "factIds": ["f_nope"]},             # no such fact
            {"text": "You are great.", "factIds": []},
        ],
    )
    b = run(writer)
    assert b.summary == ""
    assert [p.text for p in b.product] == ["Acme sells payment software to restaurants."]
    assert b.news == []
    assert [r.text for r in b.whyYouFit] == ["You cut p95 latency by 40%."]
    assert any("summary was dropped" in w for w in b.warnings)
    assert any("6 statement(s) were dropped" in w for w in b.warnings)


def test_caveats_are_added_for_what_is_missing(started):
    b = run(Writer(), Search(default=[result(1, "Acme makes software.")] ))
    assert any("interview process" in c for c in b.caveats)
    assert any("Only 1 source" in c for c in b.caveats)
    assert any("fact bank is empty" in c for c in b.caveats)


def test_only_http_links_become_sources(started):
    bad = [result(1, "x payment software", url="javascript:alert(1)"), result(2, "More text here", url="data:text/html,hi")]
    search = Search(default=GOOD_RESULTS[:3] + bad)
    b = run(Writer(product=[{"text": "Payment software.", "sources": [1, 2, 3]}]), search)
    assert all(s.url.startswith("https://") for s in b.sources)
    assert [s.n for s in b.sources] == [1, 2, 3]


# ------------------------------------------------------------------ graph

def test_it_searches_again_with_broader_queries_when_little_came_back(started):
    search = Search(default=[], pages={"about us": GOOD_RESULTS[:2], "careers": GOOD_RESULTS[2:4]})
    b = run(Writer(product=[{"text": "Payment software for restaurants.", "sources": [1]}]), search)
    assert b.status == "ready" and b.searches == 6
    assert any("about us" in q for q in search.queries) and any("careers" in q for q in search.queries)


def test_it_stops_broadening_after_one_extra_round(started):
    search = Search(default=[])
    b = run(Writer(), search)
    assert b.status == "failed" and "found nothing" in b.error
    assert len(search.queries) == 6  # 4 first, 2 broader, then it gives up


def test_a_search_quota_error_keeps_what_was_found(started):
    calls = {"n": 0}

    def post(url, headers, body):
        calls["n"] += 1
        if calls["n"] == 3:
            raise tavily.SearchQuotaExceeded("Tavily limit reached (HTTP 432)")
        return {"results": GOOD_RESULTS[:3] if calls["n"] == 1 else GOOD_RESULTS[3:]}

    b = run(Writer(product=[{"text": "Payment software.", "sources": [1]}]), post)
    assert b.status == "ready" and any("limit reached" in w for w in b.warnings)


# ---------------------------------------------------------------- failures

def test_failures_are_visible_and_keep_the_previous_brief(started):
    first = run(Writer(product=[{"text": "Payment software.", "sources": [1]}]))
    assert first.status == "ready"
    record = make()  # run it again
    again = brief_job.run("me", record.briefId, client=Writer(), model_id="m", search_key="key",
                          search_post=Search(default=[]))
    assert again.status == "failed" and "found nothing" in again.error
    assert [p.text for p in again.product] == ["Payment software."]  # the earlier content survives


def test_no_search_key_and_no_credits_are_explained(started):
    record = make()
    b = brief_job.run("me", record.briefId, client=Writer(), model_id="m", search_key="")
    assert b.status == "failed" and "searchApiKey" in b.error
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    store.add_search_credits("me", month, brief_job.MONTHLY_CREDITS)
    record = make()
    b = brief_job.run("me", record.briefId, client=Writer(), model_id="m", search_key="key", search_post=Search())
    assert b.status == "failed" and "budget is used up" in b.error


def test_a_model_error_is_shown_to_the_person(started):
    class Broken:
        def converse(self, **kw):
            raise RuntimeError("AccessDeniedException: model not available")

    b = run(Broken())
    assert b.status == "failed" and "AccessDeniedException" in b.error


def test_a_draft_that_is_not_a_brief_fails_cleanly(started):
    b = run(Writer(product="not a list"))
    assert b.status == "failed" and "unusable" in b.error


# ------------------------------------------------------------------- start

def test_start_creates_a_running_record_and_blocks_duplicates(started):
    record = make("Acme, Inc.")
    assert record.briefId == "acme" and record.status == "running" and started == [("me", "acme")]
    with pytest.raises(briefs.BriefAlreadyRunning):
        make("ACME inc")
    # a record stuck in "running" for too long is treated as dead
    stale = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    store.put_brief("me", record.model_copy(update={"requestedAt": stale}))
    assert make("Acme").status == "running"


def test_start_marks_the_record_failed_if_the_worker_cannot_be_invoked(monkeypatch):
    def boom(*a):
        raise RuntimeError("no such function")

    monkeypatch.setattr(briefs, "_invoke", boom)
    with pytest.raises(RuntimeError):
        make()
    assert store.get_brief("me", "acme").status == "failed"


def test_brief_limit(started, monkeypatch):
    monkeypatch.setattr(store, "MAX_BRIEFS", 2)
    one = make("One")
    make("Two")
    with pytest.raises(store.BriefLimitReached):
        make("Three")
    store.put_brief("me", one.model_copy(update={"status": "ready"}))
    make("One")  # refreshing an existing one is fine


# --------------------------------------------------------------- auto start

def app_at(stage, company="Acme"):
    return store.create_application("me", ApplicationInput(company=company, title="Engineer", stage=stage))


def test_auto_start_only_for_screen_and_interview(started, monkeypatch):
    monkeypatch.setenv("BRIEF_FUNCTION_NAME", "brief-fn")
    assert briefs.auto_start("me", app_at("applied")) is None
    assert briefs.auto_start("me", app_at("offer", "Globex")) is None
    got = briefs.auto_start("me", app_at("interview", "Initech"))
    assert got and got.trigger == "stage" and got.role == "Engineer" and got.company == "Initech"
    assert started == [("me", "initech")]


def test_auto_start_skips_a_fresh_brief_but_refreshes_an_old_one(started, monkeypatch):
    monkeypatch.setenv("BRIEF_FUNCTION_NAME", "brief-fn")
    now = datetime.now(timezone.utc)
    fresh = Brief(briefId="acme", company="Acme", requestedAt=now.isoformat(), finishedAt=now.isoformat(), status="ready")
    store.put_brief("me", fresh)
    assert briefs.auto_start("me", app_at("screen")) is None
    store.put_brief("me", fresh.model_copy(update={"finishedAt": (now - timedelta(days=45)).isoformat()}))
    assert briefs.auto_start("me", app_at("screen", "Acme")) is not None


def test_auto_start_never_raises_and_ignores_the_demo_profile(monkeypatch):
    monkeypatch.setenv("BRIEF_FUNCTION_NAME", "brief-fn")
    monkeypatch.setattr(briefs, "_invoke", lambda *a: (_ for _ in ()).throw(RuntimeError("down")))
    assert briefs.auto_start("me", app_at("interview")) is None
    demo = store.create_application("demo", ApplicationInput(company="Acme", title="E", stage="interview"))
    assert briefs.auto_start("demo", demo) is None


def test_the_mail_processor_starts_a_brief_when_it_moves_an_application(started, monkeypatch):
    monkeypatch.setenv("BRIEF_FUNCTION_NAME", "brief-fn")
    monkeypatch.setattr(mailproc, "_alert", lambda *a: None)
    acme = app_at("applied")
    mailproc.process("me", "mail/x1", raw_email("Interview", "Call?"),
                     client=MailBedrock(category="interview_invite", appId=acme.appId, company="Acme"), model_id="m")
    assert started == [("me", "acme")]
    # a rejection does not
    other = app_at("applied", "Globex")
    mailproc.process("me", "mail/x2", raw_email("Sorry", "No"),
                     client=MailBedrock(category="rejection", appId=other.appId, company="Globex"), model_id="m")
    assert started == [("me", "acme")]


# --------------------------------------------------------------------- API

def test_brief_api(client, auth, started):
    r = client.post("/api/briefs", json={"company": "Acme", "role": "Backend Engineer"}, headers=auth())
    assert r.status_code == 202 and r.json()["status"] == "running"
    assert client.post("/api/briefs", json={"company": "acme"}, headers=auth()).status_code == 409
    assert client.post("/api/briefs", json={"company": "  "}, headers=auth()).status_code == 422
    listed = client.get("/api/briefs", headers=auth()).json()
    assert [b["briefId"] for b in listed] == ["acme"]
    assert client.get("/api/briefs/acme", headers=auth()).json()["role"] == "Backend Engineer"
    assert client.get("/api/briefs/nope", headers=auth()).status_code == 404
    assert client.delete("/api/briefs/acme", headers=auth()).status_code == 204
    assert client.delete("/api/briefs/acme", headers=auth()).status_code == 404


def test_demo_profile_cannot_start_briefs_but_can_read_its_own(client, auth, started):
    assert client.post("/api/briefs", json={"company": "Acme"}, headers=auth(groups=("demo",))).status_code == 403
    store.put_brief("demo", Brief(briefId="acme", company="Acme", requestedAt="t", status="ready", summary="s"))
    assert len(client.get("/api/briefs", headers=auth(groups=("demo",))).json()) == 1
    assert client.get("/api/briefs", headers=auth()).json() == []


def test_moving_an_application_to_interview_in_the_app_starts_a_brief(client, auth, started, monkeypatch):
    monkeypatch.setenv("BRIEF_FUNCTION_NAME", "brief-fn")
    created = client.post("/api/applications", json={"company": "Acme", "title": "Engineer", "stage": "applied"},
                          headers=auth()).json()
    assert started == []
    client.put(f"/api/applications/{created['appId']}",
               json={"company": "Acme", "title": "Engineer", "stage": "interview"}, headers=auth())
    assert started == [("me", "acme")]
    # editing notes without a stage change does nothing more
    client.put(f"/api/applications/{created['appId']}",
               json={"company": "Acme", "title": "Engineer", "stage": "interview", "notes": "hi"}, headers=auth())
    assert len(started) == 1


# ---------------------------------------------------------- handler, alerts

def test_handler_runs_the_brief_and_announces_stage_briefs(started, monkeypatch):
    sent = []
    monkeypatch.setattr(brief_job.notify, "alert", lambda *a: sent.append(a))
    record = make(trigger="stage")
    monkeypatch.setattr(brief_job.boto3, "client", lambda name, *a, **k: Writer(
        product=[{"text": "Payment software.", "sources": [1]}]))
    monkeypatch.setattr(brief_job, "_search_key", lambda: "key")
    monkeypatch.setattr(brief_job.tavily, "_post", Search())
    monkeypatch.setattr(brief_job, "run", brief_job.run)  # real run
    out = handlers.brief({"profileId": "me", "briefId": record.briefId}, None)
    assert out["status"] == "ready"
    assert len(sent) == 1 and "brief ready for Acme" in sent[0][0] and sent[0][2] == "info"


def test_handler_without_an_id_does_nothing():
    assert handlers.brief({}, None) == {"ok": False}
