from datetime import datetime, timezone

import pytest

from app import store
from app.models import FactInput, Preferences, WatchCompany
from jobs import adzuna, ats, scout

from .test_scout import FakeBedrock, fake_get

KEYS = ("test-app-id", "test-app-key")


def item(job_id, title, company, place, created="2026-12-17T08:00:00Z", **extra):
    return {"id": job_id, "title": title, "company": {"display_name": company}, "location": {"display_name": place},
            "created": created, "redirect_url": f"https://www.adzuna.com/land/ad/{job_id}?se=x",
            "description": "Build <strong>services</strong> in Python on AWS...", "salary_min": 90000, "salary_max": 110000,
            "salary_is_predicted": "0", **extra}


PREFS = Preferences(targetRoles=["Software Engineer", "Platform Engineer (Backend)"],
                    locations=["New York, NY", "Remote (US)", "Brooklyn, NY"], avoidTitleWords=["senior"])


def test_places_skip_remote_and_queries_cover_every_pair():
    assert adzuna.places(PREFS) == ["New York", "Brooklyn"]
    assert adzuna.queries(PREFS) == [
        ("Software Engineer", "New York"), ("Platform Engineer Backend", "New York"),
        ("Software Engineer", "Brooklyn"), ("Platform Engineer Backend", "Brooklyn"),
    ]
    assert adzuna.queries(Preferences(locations=["Remote"])) == []


def test_the_cursor_rotates_through_all_queries_and_wraps():
    qs = list(range(5))
    first, cursor = adzuna.pick(qs, 0, 3)
    second, cursor = adzuna.pick(qs, cursor, 3)
    assert first == [0, 1, 2] and second == [3, 4, 0] and cursor == 1
    assert adzuna.pick([], 0, 3) == ([], 0) and adzuna.pick(qs, 2, 0) == ([], 2)


def test_the_request_asks_for_titles_in_a_place_newest_first():
    url = adzuna.build_url("ID", "KEY", "Software Engineer", "New York", 14)
    assert url.startswith("https://api.adzuna.com/v1/api/jobs/us/search/1?")
    for part in ("title_only=Software+Engineer", "where=New+York", "max_days_old=14", "sort_by=date", "results_per_page=50"):
        assert part in url


def test_results_are_cleaned_and_unusable_ones_dropped():
    good = adzuna.normalize(item("4501", "<strong>Software</strong> Engineer I", "Acme Corp", "Brooklyn, Kings County"))
    assert good.key == "adzuna:4501" and good.title == "Software Engineer I" and good.company == "Acme Corp"
    assert good.ats == "adzuna" and good.source == "adzuna" and good.salary == "$90K-$110K"
    assert good.description == "Build services in Python on AWS..." and good.posted_at == "2026-12-17T08:00:00Z"
    assert adzuna.normalize(item("4502", "Engineer", "Acme", "NYC", salary_is_predicted="1")).salary == ""
    assert adzuna.normalize({**item("4503", "Engineer", "Acme", "NYC"), "redirect_url": "javascript:alert(1)"}) is None
    assert adzuna.normalize(item("4504", "Engineer", "", "NYC")) is None
    assert adzuna.normalize(item("bad id!", "Engineer", "Acme", "NYC")) is None


@pytest.mark.parametrize("code,expect", [(401, "rejected the keys"), (403, "rejected the keys"), (429, "limit is reached")])
def test_errors_are_explained_and_never_include_the_keys(code, expect):
    def get(url):
        raise ats.BoardError(f"HTTP {code}")

    jobs, made, cursor, warnings = adzuna.run(*KEYS, PREFS, 0, 3, get)
    assert jobs == [] and made == 0 and cursor == 0  # retried first next time
    assert len(warnings) == 1 and expect in warnings[0]
    assert not any(k in w for w in warnings for k in KEYS)


def test_a_failed_search_is_skipped_and_the_rest_continue():
    calls = []

    def get(url):
        calls.append(url)
        if len(calls) == 1:
            raise ats.BoardError("could not read board (timed out)")
        return {"results": [item("4501", "Software Engineer", "Acme", "New York, New York"),
                            item("4501", "Software Engineer", "Acme", "New York, New York")]}

    jobs, made, cursor, warnings = adzuna.run(*KEYS, PREFS, 0, 3, get)
    assert made == 3 and cursor == 3 and [j.key for j in jobs] == ["adzuna:4501"]  # the same role twice is one
    assert len(warnings) == 1 and "failed" in warnings[0] and not any(k in warnings[0] for k in KEYS)


# ----------------------------------------------------------------- the scan

ADZUNA_RESULTS = {"results": [
    item("5001", "Software Engineer", "Acme", "New York, New York"),            # on Acme's board, which is scanned
    item("5002", "Junior Software Engineer", "Initech", "New York, New York"),  # new
    item("5003", "Software Engineer II", "Globex", "Dublin, Ireland"),          # wrong place
    item("5004", "Senior Software Engineer", "Hooli", "New York, New York"),    # avoid word
    item("5005", "Junior Software Engineer", "Initech Inc.", "Brooklyn, Kings County"),  # same role again, other spelling
]}


@pytest.fixture
def seeded():
    fact = store.create_fact("me", FactInput(type="project", title="Serverless apps", text="Built serverless AWS apps."))
    store.put_preferences("me", Preferences(
        targetRoles=["Software Engineer"], locations=["New York, NY"], avoidTitleWords=["senior"],
        levelCheck=False, perCompany=5,  # these tests are about sources and shares, not the one-role-per-company default
        watchlist=[WatchCompany(name="Acme", ats="greenhouse", boardToken="acme")],
    ))
    return fact


def run(seeded, keys=KEYS, **kw):
    requests = []

    def get(url):
        if "api.adzuna.com" in url:
            requests.append(url)
            return ADZUNA_RESULTS
        return fake_get(url)

    bedrock = FakeBedrock(seeded.factId)
    status = scout.run("me", get=get, client=bedrock, model_id="m", search_key=lambda: "", adzuna_keys=lambda: keys, **kw)
    return status, bedrock, requests


def test_adzuna_roles_are_filtered_deduplicated_scored_and_saved(seeded):
    status, bedrock, requests = run(seeded)
    assert len(requests) == 1  # one role in one place
    assert status.funnel["adzuna"] == 5
    assert status.funnel["adzuna_on_boards"] == 2  # Acme's own board has it; Initech's second spelling is already a candidate
    assert status.funnel["adzuna_dropped"] == 2 and status.funnel["adzuna_new"] == 1
    saved = {p.postingKey: p for p in store.list_postings("me")}
    assert "adzuna:5002" in saved and not {"adzuna:5001", "adzuna:5003", "adzuna:5004", "adzuna:5005"} & set(saved)
    post = saved["adzuna:5002"]
    assert post.source == "adzuna" and post.ats == "adzuna" and post.company == "Initech"
    assert post.url == "https://www.adzuna.com/land/ad/5002?se=x" and post.salary == "$90K-$110K"
    assert any("job search listing" in p for p in bedrock.prompts)


def test_calls_are_counted_the_cursor_moves_and_the_next_scan_does_not_rescore(seeded):
    run(seeded)
    month = "adzuna-" + datetime.now(timezone.utc).strftime("%Y-%m")
    assert store.usage("me", month) == 1
    assert store.get_cursor("me", store.ADZUNA_CURSOR_SORT_KEY) == 0  # one query, so it wraps to the start
    status, bedrock, _ = run(seeded)
    assert store.usage("me", month) == 2
    assert status.funnel["adzuna_new"] == 0 and status.funnel["adzuna_on_boards"] == 3 and bedrock.prompts == []


def test_without_keys_adzuna_is_off_with_a_hint(seeded):
    status, _, requests = run(seeded, keys=("", ""))
    assert requests == [] and any("Adzuna is off" in w for w in status.warnings) and "adzuna" not in status.funnel


def test_the_monthly_budget_and_the_per_run_setting_are_respected(seeded, monkeypatch):
    monkeypatch.setattr(scout, "ADZUNA_MONTHLY_CALLS", 0)
    status, _, requests = run(seeded)
    assert requests == [] and any("budget is used up" in w for w in status.warnings)
    monkeypatch.setattr(scout, "ADZUNA_MONTHLY_CALLS", 800)
    monkeypatch.setattr(scout, "ADZUNA_CALLS_PER_RUN", 0)
    status, _, requests = run(seeded)
    assert requests == [] and not any("Adzuna" in w for w in status.warnings)


def test_a_role_in_both_an_alert_and_adzuna_is_scored_once(seeded):
    from app.models import AlertJob

    store.put_alert_jobs("me", [AlertJob(key="linkedin:4500000099", source="linkedin", company="Initech", title="Junior Software Engineer",
                                         location="New York, NY", url="https://www.linkedin.com/jobs/view/4500000099/", receivedAt=store._now())])
    status, _, _ = run(seeded)
    assert status.funnel["alerts_new"] == 1 and status.funnel["adzuna_new"] == 0
    assert len([p for p in store.list_postings("me") if p.company.startswith("Initech")]) == 1


def test_company_boards_keep_their_share_of_the_scoring_slots(seeded, monkeypatch):
    """Adzuna and alert roles are fresher and rank high, but a share of the slots stays with company boards."""
    monkeypatch.setattr(scout, "MAX_SCORED_PER_RUN", 4)
    many = {"results": [item(str(6000 + i), f"Junior Software Engineer {i}", f"Startup{i}", "New York, New York",
                             created="2026-12-18T08:00:00Z") for i in range(12)]}

    def get(url):
        if "api.adzuna.com" in url:
            return many
        return fake_get(url)

    prefs = store.get_preferences("me").model_copy(update={"boardShare": 50, "alertShare": 0})
    store.put_preferences("me", prefs)
    status = scout.run("me", get=get, client=FakeBedrock(seeded.factId), model_id="m", search_key=lambda: "", adzuna_keys=lambda: KEYS)
    assert status.funnel["adzuna_new"] == 12
    assert (status.funnel["queue_boards"], status.funnel["queue_adzuna"]) == (2, 2)   # half the slots held for boards
    assert sum(p.source == "adzuna" for p in store.list_postings("me")) == 2
