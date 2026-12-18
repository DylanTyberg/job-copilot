import boto3
import pytest

from app import store
from app.models import FactInput, Preferences, WatchCompany
from jobs import ats, scout, scoring

NO_SEARCH = {"search_key": lambda: ""}

GH_LIST = {
    "jobs": [
        {"id": 1, "title": "Software Engineer", "absolute_url": "https://boards.example/1",
         "location": {"name": "New York, NY"}, "first_published": "2026-12-01T00:00:00Z"},
        {"id": 2, "title": "Senior Software Engineer", "absolute_url": "https://boards.example/2",
         "location": {"name": "New York, NY"}},
        {"id": 3, "title": "Software Engineer", "absolute_url": "https://boards.example/3",
         "location": {"name": "Dublin"}},
        {"id": 4, "title": "Software Engineer, Infra", "absolute_url": "https://boards.example/4",
         "location": {"name": "New York, NY"}, "first_published": "2026-12-10T00:00:00Z"},
    ]
}


def fake_get(url):
    if url.endswith("/boards/acme/jobs"):
        return GH_LIST
    if "/boards/acme/jobs/" in url:
        return {"content": "&lt;p&gt;Build things on AWS.&lt;/p&gt;"}
    if "missing" in url:
        raise ats.BoardError("board not found (check the board token)")
    raise AssertionError(f"unexpected url {url}")


class FakeBedrock:
    def __init__(self, fact_id, fail_for=()):
        self.fact_id = fact_id
        self.fail_for = fail_for
        self.prompts = []

    def converse(self, **kwargs):
        prompt = kwargs["messages"][0]["content"][0]["text"]
        self.prompts.append(prompt)
        if any(marker in prompt for marker in self.fail_for):
            raise RuntimeError("throttled")
        score = 91 if "Infra" in prompt else 62
        data = {
            "score": score, "summary": "Fits.", "concerns": [], "dealBreaker": False,
            "reasons": [{"text": "Built serverless AWS apps.", "factIds": [self.fact_id]}],
        }
        return {"output": {"message": {"content": [{"toolUse": {"name": scoring.TOOL_NAME, "input": data}}]}}}


@pytest.fixture
def seeded():
    fact = store.create_fact("me", FactInput(type="project", title="Serverless apps", text="Built serverless AWS apps."))
    store.put_preferences(
        "me",
        Preferences(
            targetRoles=["Software Engineer"], locations=["New York, NY"], avoidTitleWords=["senior"],
            watchlist=[
                WatchCompany(name="Acme", ats="greenhouse", boardToken="acme"),
                WatchCompany(name="Ghost", ats="lever", boardToken="missing"),
                WatchCompany(name="Other", ats="other", boardToken="x"),
            ],
        ),
    )
    return fact


def test_scan_filters_scores_saves_and_reports(seeded):
    bedrock = FakeBedrock(seeded.factId)
    status = scout.run("me", get=fake_get, client=bedrock, model_id="m", **NO_SEARCH)

    assert status.state == "done" and status.finishedAt
    assert status.companies == 2  # "other" boards are skipped
    assert status.postingsSeen == 4
    assert status.candidates == 2  # the senior and Dublin roles are filtered out
    assert status.scored == 2 and status.strong == 1
    assert any("Ghost" in w and "board not found" in w for w in status.warnings)
    assert len(bedrock.prompts) == 2
    assert "Build things on AWS." in bedrock.prompts[0]

    postings = store.list_postings("me")
    assert [(p.score, p.postingKey) for p in postings] == [(91, "greenhouse:acme:4"), (62, "greenhouse:acme:1")]
    top = postings[0]
    assert top.status == "new" and top.reasons[0].factIds == [seeded.factId] and top.url == "https://boards.example/4"
    assert store.get_scan("me").state == "done"


def test_second_scan_skips_postings_it_has_already_scored(seeded):
    scout.run("me", get=fake_get, client=FakeBedrock(seeded.factId), model_id="m", **NO_SEARCH)
    again = FakeBedrock(seeded.factId)
    status = scout.run("me", get=fake_get, client=again, model_id="m", **NO_SEARCH)
    assert status.candidates == 0 and again.prompts == []


def test_a_failed_posting_is_not_saved_and_is_retried_next_time(seeded):
    status = scout.run("me", get=fake_get, client=FakeBedrock(seeded.factId, fail_for=["Infra"]), model_id="m", **NO_SEARCH)
    assert status.scored == 1
    assert any("could not be scored" in w for w in status.warnings)
    assert [p.postingKey for p in store.list_postings("me")] == ["greenhouse:acme:1"]
    retry = scout.run("me", get=fake_get, client=FakeBedrock(seeded.factId), model_id="m", **NO_SEARCH)
    assert retry.candidates == 1 and retry.scored == 1


def test_cap_scores_only_the_newest(seeded, monkeypatch):
    monkeypatch.setattr(scout, "MAX_SCORED_PER_RUN", 1)
    status = scout.run("me", get=fake_get, client=FakeBedrock(seeded.factId), model_id="m", **NO_SEARCH)
    assert status.scored == 1
    assert [p.postingKey for p in store.list_postings("me")] == ["greenhouse:acme:4"]
    assert any("1 more matching roles were not looked at" in w for w in status.warnings)


def test_empty_watchlist_and_empty_fact_bank_are_explained():
    status = scout.run("me", get=fake_get, client=FakeBedrock("x"), model_id="m", **NO_SEARCH)
    assert status.state == "done" and "Nothing to scan" in status.warnings[0]

    store.put_preferences("me", Preferences(watchlist=[WatchCompany(name="Acme", ats="greenhouse", boardToken="acme")]))
    status = scout.run("me", get=fake_get, client=FakeBedrock("x"), model_id="m", **NO_SEARCH)
    assert any("fact bank is empty" in w for w in status.warnings)


def test_running_out_of_time_still_writes_the_final_status(seeded):
    status = scout.run("me", get=fake_get, client=FakeBedrock(seeded.factId), model_id="m", seconds_left=lambda: 10, **NO_SEARCH)
    assert status.state == "done" and status.scored == 0
    assert any("Ran out of time" in w for w in status.warnings)
    assert store.get_scan("me").finishedAt


def test_one_board_returning_garbage_does_not_stop_the_scan(seeded):
    def get(url):
        if "acme" in url and url.endswith("/jobs"):
            return {"jobs": "not a list"}
        return fake_get(url)

    status = scout.run("me", get=get, client=FakeBedrock(seeded.factId), model_id="m", **NO_SEARCH)
    assert status.state == "done"
    assert any("Acme" in w and "unexpected" in w for w in status.warnings)


def test_crash_marks_the_scan_as_failed(seeded, monkeypatch):
    def boom(profile_id):
        raise RuntimeError("database down")

    monkeypatch.setattr(store, "list_facts", boom)
    with pytest.raises(RuntimeError):
        scout.run("me", get=fake_get, client=FakeBedrock(seeded.factId), model_id="m", **NO_SEARCH)
    saved = store.get_scan("me")
    assert saved.state == "error" and saved.finishedAt


def test_strong_roles_send_one_digest_email(seeded, monkeypatch):
    sns = boto3.client("sns")
    arn = sns.create_topic(Name="alerts")["TopicArn"]
    monkeypatch.setenv("ALERTS_TOPIC_ARN", arn)
    monkeypatch.setenv("APP_URL", "https://jobs.example.com")
    sent = []
    real = boto3.client

    class Spy:
        def __init__(self, inner):
            self.inner = inner

        def publish(self, **kwargs):
            sent.append(kwargs)
            return self.inner.publish(**kwargs)

    monkeypatch.setattr(scout.boto3, "client", lambda name, *a, **k: Spy(real(name, *a, **k)) if name == "sns" else real(name, *a, **k))
    scout.run("me", get=fake_get, client=FakeBedrock(seeded.factId), model_id="m", **NO_SEARCH)
    assert len(sent) == 1
    assert sent[0]["Subject"] == "Job Copilot: 1 strong new role"
    assert "91  Acme: Software Engineer, Infra" in sent[0]["Message"] and "https://jobs.example.com" in sent[0]["Message"]
    assert sent[0]["MessageAttributes"]["severity"]["StringValue"] == "info"


def test_roles_asking_for_too_many_years_are_skipped_without_a_model_call(seeded):
    prefs = store.get_preferences("me")
    prefs.maxYearsExperience = 3
    store.put_preferences("me", prefs)

    def get(url):
        if "/boards/acme/jobs/4" in url:
            return {"content": "&lt;p&gt;Requires 6+ years of experience.&lt;/p&gt;"}
        return fake_get(url)

    bedrock = FakeBedrock(seeded.factId)
    status = scout.run("me", get=get, client=bedrock, model_id="m", **NO_SEARCH)
    assert status.skipped == 1 and status.scored == 1 and len(bedrock.prompts) == 1
    skipped = store.list_postings("me", "dismissed")
    assert [p.postingKey for p in skipped] == ["greenhouse:acme:4"]
    assert "6+ years" in skipped[0].summary
    # not looked at again next time
    again = scout.run("me", get=get, client=FakeBedrock(seeded.factId), model_id="m", **NO_SEARCH)
    assert again.candidates == 0


def test_skips_do_not_use_up_the_scoring_cap(seeded, monkeypatch):
    prefs = store.get_preferences("me")
    prefs.maxYearsExperience = 3
    store.put_preferences("me", prefs)
    monkeypatch.setattr(scout, "MAX_SCORED_PER_RUN", 1)

    def get(url):
        if "/boards/acme/jobs/4" in url:  # the newest role, which is skipped for years
            return {"content": "&lt;p&gt;8+ years of experience required.&lt;/p&gt;"}
        return fake_get(url)

    status = scout.run("me", get=get, client=FakeBedrock(seeded.factId), model_id="m", **NO_SEARCH)
    assert status.skipped == 1 and status.scored == 1  # the older role still got its one scoring call


class BrokenBedrock:
    def __init__(self):
        self.calls = 0

    def converse(self, **kwargs):
        self.calls += 1
        raise RuntimeError(
            "An error occurred (ValidationException) when calling the Converse operation: "
            "Invocation of model ID anthropic.claude-sonnet-5 with on-demand throughput isn't supported."
        )


def test_a_systemic_model_error_is_shown_and_stops_the_scan_early(seeded, monkeypatch):
    # many candidates, all failing the same way
    jobs = {"jobs": [{"id": i, "title": "Software Engineer", "absolute_url": f"https://b.example/{i}",
                      "location": {"name": "New York, NY"}} for i in range(40)]}
    monkeypatch.setattr(scout, "STOP_AFTER_FAILURES", 8)

    def get(url):
        return jobs if url.endswith("/boards/acme/jobs") else {"content": "x"}

    broken = BrokenBedrock()
    status = scout.run("me", get=get, client=broken, model_id="m", **NO_SEARCH)
    assert status.scored == 0 and broken.calls < 40
    first = status.warnings[0]
    assert "could not be scored" in first and "on-demand throughput" in first and "ValidationException" in first
    assert any("Stopped scoring" in w for w in status.warnings)
    assert any("not looked at" in w for w in status.warnings)
    assert store.list_postings("me") == []


def test_old_postings_are_ignored_and_not_saved(seeded):
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    jobs = {"jobs": [
        {"id": 1, "title": "Software Engineer", "absolute_url": "https://b.example/1", "location": {"name": "New York, NY"},
         "first_published": (now - timedelta(days=2)).isoformat()},
        {"id": 2, "title": "Software Engineer", "absolute_url": "https://b.example/2", "location": {"name": "New York, NY"},
         "first_published": (now - timedelta(days=20)).isoformat()},
    ]}
    prefs = store.get_preferences("me")
    prefs.maxPostingAgeDays = 7
    store.put_preferences("me", prefs)

    def get(url):
        return jobs if url.endswith("/boards/acme/jobs") else {"content": "x"}

    status = scout.run("me", get=get, client=FakeBedrock(seeded.factId), model_id="m", **NO_SEARCH)
    assert status.postingsSeen == 2 and status.candidates == 1 and status.scored == 1
    assert [p.postingKey for p in store.list_postings("me")] == ["greenhouse:acme:1"]
