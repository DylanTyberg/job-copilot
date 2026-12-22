import json

import pytest

from app import store
from app.models import FactInput, Preferences, WatchCompany
from jobs import discovery, scout, scoring, tavily
from jobs.discovery import board_from_url, build_queries, pick_queries


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://boards.greenhouse.io/acme/jobs/123", ("greenhouse", "acme")),
        ("https://job-boards.greenhouse.io/acme-corp/jobs/123?gh_src=x", ("greenhouse", "acme-corp")),
        ("https://boards.greenhouse.io/embed/job_app?for=tinyco&token=9", ("greenhouse", "tinyco")),
        ("https://jobs.lever.co/widgets/6ed76ce8-4156", ("lever", "widgets")),
        ("https://jobs.ashbyhq.com/new-startup/34413f8d", ("ashby", "new-startup")),
        ("https://apply.workable.com/tinyco/j/ABC123DEF4/", ("workable", "tinyco")),
        ("https://apply.workable.com/j/ABC123DEF4", None),
        ("https://acme.workable.com/jobs/123456", ("workable", "acme")),
        ("https://jobs.smartrecruiters.com/Acme1/743999-software-engineer", ("smartrecruiters", "Acme1")),
        ("https://jobs.smartrecruiters.com/oneclick-ui/company/Acme1/publication/abc", ("smartrecruiters", "Acme1")),
        ("https://jobs.smartrecruiters.com/oneclick-ui", None),
        ("https://www.workable.com/jobs", None),
        ("https://boards.greenhouse.io/embed/job_app", None),
        ("https://boards.greenhouse.io/", None),
        ("https://example.com/acme/jobs/1", None),
        ("https://evil.example/boards.greenhouse.io/acme", None),
        ("https://jobs.lever.co/%2e%2e/x", None),
    ],
)
def test_board_from_url(url, expected):
    assert board_from_url(url) == expected


def test_queries_cover_roles_places_keywords_and_every_host_group():
    prefs = Preferences(targetRoles=["Software Engineer", "AI Engineer"], locations=["New York, NY", "Remote (US)"],
                        discoveryKeywords=["startup"])
    queries = build_queries(prefs)
    # 2 variants (plain + startup) x 2 roles x 2 places x 4 host groups
    assert len(queries) == 32
    texts = {q[0] for q in queries}
    assert "Software Engineer New York job" in texts and "AI Engineer startup remote job" in texts
    groups = {tuple(q[1]) for q in queries}
    assert ("jobs.lever.co",) in groups and ("jobs.ashbyhq.com",) in groups
    assert any("apply.workable.com" in q[1] for q in queries)
    # page text is only requested for the single-posting hosts
    assert all(q[2] == ("apply.workable.com" in q[1]) for q in queries)
    # neighbouring queries differ in host group, so a short run samples all groups
    assert len({tuple(q[1]) for q in queries[:4]}) == 4


def test_queries_have_sane_defaults():
    assert build_queries(Preferences())[0][0] == "Software Engineer remote job"


def test_pick_queries_rotates_and_wraps():
    allq = list(range(10))
    chosen, cursor = pick_queries(allq, 0, 4)
    assert chosen == [0, 1, 2, 3] and cursor == 4
    chosen, cursor = pick_queries(allq, 8, 4)
    assert chosen == [8, 9, 0, 1] and cursor == 2
    assert pick_queries(allq, 3, 50)[0] == allq[3:] + allq[:3]
    assert pick_queries([], 0, 5) == ([], 0)


def result(url, title="Software Engineer - Acme", content="About the role"):
    return {"url": url, "title": title, "content": content}


def test_run_queries_collects_boards_and_web_jobs():
    prefs = Preferences(targetRoles=["Software Engineer"], avoidTitleWords=["senior"])
    calls = []

    def post(url, headers, body):
        calls.append((url, headers, body))
        if "jobs.lever.co" in body["include_domains"]:
            return {"results": [result("https://jobs.lever.co/widgets/abc"), result("https://jobs.lever.co/widgets/def")]}
        return {"results": [
            result("https://jobs.jobvite.com/tinyco/job/ABC123", "Software Engineer at TinyCo - Workable"),
            result("https://jobs.jobvite.com/tinyco/job/OLD", "Senior Software Engineer at TinyCo"),
            result("https://jobs.jobvite.com/tinyco/job/DES", "Product Designer at TinyCo"),
            result("https://spam.example/jobs", "Software Engineer"),
        ]}

    queries = [("Software Engineer New York job", ["jobs.lever.co"], False),
               ("Software Engineer New York job", ["apply.workable.com"], True)]
    found, made, warnings = discovery.run_queries("tvly-key", queries, prefs, post=post)

    assert made == 2 and warnings == []
    assert found.boards["lever:widgets"]["hits"] == 2
    assert [j.title for j in found.web_jobs] == ["Software Engineer at TinyCo - Workable"]
    job = found.web_jobs[0]
    assert job.key.startswith("web:") and job.ats == "web" and job.company == ""
    url, headers, body = calls[0]
    assert url == tavily.ENDPOINT and headers["Authorization"] == "Bearer tvly-key"
    assert body["search_depth"] == "basic" and body["include_domains"] == ["jobs.lever.co"]
    assert "include_raw_content" not in body and calls[1][2]["include_raw_content"] == "text"


def test_quota_error_stops_further_searches_and_bad_key_is_reported():
    def quota(url, headers, body):
        raise tavily.SearchQuotaExceeded("Tavily limit reached (HTTP 432)")

    found, made, warnings = discovery.run_queries("k", [("a", ["x"], False)] * 3, Preferences(), post=quota)
    assert made == 0 and len(warnings) == 1 and "limit reached" in warnings[0]

    def bad_key(url, headers, body):
        raise tavily.SearchError("Tavily rejected the API key (check searchApiKey in the secret)")

    _, made, warnings = discovery.run_queries("k", [("a", ["x"], False)] * 3, Preferences(), post=bad_key)
    assert made == 0 and len(warnings) == 1


# ---------------------------------------------------------------- in the scout

GH_NEWCO = {"jobs": [
    {"id": 7, "title": "Software Engineer", "company_name": "NewCo Labs", "absolute_url": "https://boards.example/7",
     "location": {"name": "Remote - US"}, "first_published": "2026-12-05T00:00:00Z"},
]}


def get(url):
    if url.endswith("/boards/newco/jobs"):
        return GH_NEWCO
    if "/boards/newco/jobs/" in url:
        return {"content": "&lt;p&gt;Build with AWS.&lt;/p&gt;"}
    if "gone" in url:
        raise scout.ats.BoardError("board not found (check the board token)")
    return {"jobs": []}


class Bedrock:
    def __init__(self, fact_id):
        self.fact_id = fact_id
        self.prompts = []

    def converse(self, **kwargs):
        prompt = kwargs["messages"][0]["content"][0]["text"]
        self.prompts.append(prompt)
        data = {"score": 85, "summary": "Fits.", "concerns": [], "dealBreaker": False,
                "reasons": [{"text": "Built serverless AWS apps.", "factIds": [self.fact_id]}]}
        if "Closed role" in prompt:
            data = {**data, "score": 40, "notAPosting": True}
        if "(not extracted, see the text)" in prompt and "Closed role" not in prompt:
            data = {**data, "company": "TinyCo", "jobTitle": "Software Engineer"}
        return {"output": {"message": {"content": [{"toolUse": {"name": scoring.TOOL_NAME, "input": data}}]}}}


def search_post_factory(log):
    def post(url, headers, body):
        log.append(body)
        if "boards.greenhouse.io" in body["include_domains"]:
            return {"results": [result("https://boards.greenhouse.io/newco/jobs/7"),
                                result("https://boards.greenhouse.io/gone/jobs/1"),
                                result("https://boards.greenhouse.io/acme/jobs/9")]}
        if "apply.workable.com" in body["include_domains"]:
            return {"results": [
                result("https://jobs.jobvite.com/tinyco/job/ABC", "Software Engineer at TinyCo", "Python and AWS role."),
                result("https://jobs.jobvite.com/tinyco/job/CLOSED", "Software Engineer - Closed", "Closed role page"),
            ]}
        return {"results": []}
    return post


@pytest.fixture
def setup():
    fact = store.create_fact("me", FactInput(type="project", title="Serverless apps", text="Built serverless AWS apps."))
    store.put_preferences("me", Preferences(
        targetRoles=["Software Engineer", "Backend Engineer"], locations=["Remote (US)", "New York, NY"],
        discoveryKeywords=["startup"],
        watchlist=[WatchCompany(name="Acme", ats="greenhouse", boardToken="acme")]))
    return fact


def run(fact, **kw):
    log = []
    kwargs = dict(get=get, client=Bedrock(fact.factId), model_id="m", search_key=lambda: "tvly-test",
                  search_post=search_post_factory(log))
    kwargs.update(kw)
    return scout.run("me", **kwargs), log, kwargs["client"]


def test_scan_discovers_a_board_reads_it_and_scores_web_postings(setup):
    status, log, bedrock = run(setup)

    assert status.state == "done" and status.searches == len(log) == 8
    assert status.newCompanies == 2  # newco and gone; acme is already on the watchlist
    assert status.webResults == 2

    discovered = {c.companyKey: c for c in store.list_discovered("me")}
    assert set(discovered) == {"greenhouse:newco", "greenhouse:gone"}
    assert discovered["greenhouse:newco"].name == "NewCo Labs"  # taken from the board's own company name
    assert discovered["greenhouse:gone"].status == "ignored" and "not found" in discovered["greenhouse:gone"].note

    by_key = {p.postingKey: p for p in store.list_postings("me", "new")}
    board_post = by_key["greenhouse:newco:7"]
    assert board_post.source == "discovered" and board_post.companyKey == "greenhouse:newco"
    assert board_post.company == "NewCo Labs"
    web_post = next(p for p in by_key.values() if p.source == "web")
    assert web_post.company == "TinyCo" and web_post.title == "Software Engineer" and web_post.ats == "web"

    # the closed page is stored as dismissed (so it isn't re-scored) and doesn't count as scored
    dismissed = store.list_postings("me", "dismissed")
    assert len(dismissed) == 1 and dismissed[0].score == 0 and "not an open job posting" in dismissed[0].summary
    assert status.scored == 2


def test_discovered_boards_are_rescanned_but_known_postings_are_not_rescored(setup):
    run(setup)
    status, _, bedrock = run(setup)
    assert status.candidates == 0 and bedrock.prompts == []
    assert status.companies == 2  # acme and the one active discovered board; ignored ones are skipped


def test_ignored_boards_are_not_scanned_and_watched_ones_are_not_duplicated(setup):
    run(setup)
    store.set_discovered_status("me", "greenhouse:newco", "ignored")
    fetched = []

    def tracking_get(url):
        fetched.append(url)
        return get(url)

    status, _, _ = run(setup, get=tracking_get)
    assert not any("/boards/newco/" in u for u in fetched)

    prefs = store.get_preferences("me")
    prefs.watchlist.append(WatchCompany(name="NewCo", ats="greenhouse", boardToken="newco"))
    store.put_preferences("me", prefs)
    store.set_discovered_status("me", "greenhouse:newco", "active")
    fetched.clear()
    run(setup, get=tracking_get)
    assert sum("/boards/newco/jobs" in u and not u.rsplit("/", 1)[-1].isdigit() for u in fetched) == 1


def test_queries_rotate_between_scans(setup):
    _, first, _ = run(setup)
    _, second, _ = run(setup)
    assert [b["query"] for b in first] != [b["query"] for b in second]
    assert store.get_cursor("me") == 16 % len(build_queries(store.get_preferences("me")))


def test_monthly_credit_cap_pauses_discovery(setup, monkeypatch):
    monkeypatch.setattr(scout, "TAVILY_MONTHLY_CREDITS", 10)
    status, log, _ = run(setup)
    assert len(log) == 8
    status, log, _ = run(setup)  # only 2 credits left this month
    assert len(log) == 2 and status.searches == 2
    status, log, _ = run(setup)
    assert log == [] and any("budget" in w for w in status.warnings)


def test_missing_key_turns_discovery_off_but_the_watchlist_still_scans(setup):
    status, log, _ = run(setup, search_key=lambda: "")
    assert log == [] and status.searches == 0
    assert any("Discovery is off" in w and "searchApiKey" in w for w in status.warnings)
    assert status.state == "done"


def test_discovered_company_cap(setup, monkeypatch):
    monkeypatch.setattr(scout, "MAX_ACTIVE_DISCOVERED", 1)
    status, _, _ = run(setup)
    assert status.newCompanies == 1 and any("Already tracking 1" in w for w in status.warnings)
