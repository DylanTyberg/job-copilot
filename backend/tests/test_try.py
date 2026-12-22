import socket

import pytest

from app import spend, store
from app.models import FactInput, Preferences, TryRequest
from jobs import ats, scoring, tryit

from .test_scout import FakeBedrock, board


@pytest.fixture
def setup():
    fact = store.create_fact("me", FactInput(type="project", title="Serverless apps", tags=["aws"], text="Built serverless AWS apps."))
    store.put_preferences("me", Preferences(
        targetRoles=["Software Engineer"], locations=["New York, NY"], avoidTitleWords=["senior"],
        maxYearsExperience=3, mustHave=["aws"], avoidKeywords=["security clearance"], profile="New grad."))
    return fact


def run(req, fact, fetch=None, get=None, usage=None):
    return tryit.run("me", req, FakeBedrock(fact.factId, usage=usage), "m",
                     get=get or ats.http_get, fetch=fetch or (lambda url: ""))


TEXT = "Software Engineer in New York. Build things on AWS with a small team. " * 3


# ------------------------------------------------------------------- results

def test_pasted_text_is_scored_and_explained(setup):
    out = run(TryRequest(text=TEXT, company="Acme", title="Junior Software Engineer"), setup,
              usage={"inputTokens": 3000, "outputTokens": 500})
    assert out["company"] == "Acme" and out["title"] == "Junior Software Engineer"
    assert out["assessment"]["score"] == 62 and out["assessment"]["reasons"][0]["factIds"] == [setup.factId]
    assert out["points"] == 30 + 15 + 6 and any('"junior" in title +30' in s for s in out["signals"])
    assert out["wouldBeSkipped"] == []
    assert out["factsShown"] == [{"factId": setup.factId, "title": "Serverless apps"}]
    assert out["costMicros"] == 16_500 and spend.month_spent_micros("me") == 16_500


def test_it_names_every_free_filter_that_would_skip_the_posting(setup):
    text = "Senior role. Requires 8+ years of experience and an active security clearance. " * 3
    out = run(TryRequest(text=text, title="Senior Designer"), setup)
    reasons = " ".join(out["wouldBeSkipped"])
    assert "target roles" in reasons and "skip-title" in reasons and "8+ years" in reasons and "security clearance" in reasons
    assert out["assessment"]["score"] == 62       # you still get the model's opinion


def test_nothing_is_saved(setup):
    run(TryRequest(text=TEXT, title="Software Engineer"), setup)
    assert store.list_postings("me") == []


def test_the_model_can_fill_in_a_missing_company_and_title(setup):
    class Names(FakeBedrock):
        def converse(self, **kw):
            out = super().converse(**kw)
            out["output"]["message"]["content"][0]["toolUse"]["input"].update(company="Globex", jobTitle="Platform Engineer")
            return out

    out = tryit.run("me", TryRequest(text=TEXT), Names(setup.factId), "m")
    assert out["company"] == "Globex" and out["title"] == "Platform Engineer"


def test_an_unusable_model_answer_is_reported_but_still_costs(setup):
    class Garbled(FakeBedrock):
        def converse(self, **kw):
            return {"output": {"message": {"content": [{"text": "sorry"}]}}, "usage": {"inputTokens": 3000, "outputTokens": 500}}

    with pytest.raises(tryit.TryError, match="unusable"):
        tryit.run("me", TryRequest(text=TEXT), Garbled(setup.factId), "m")
    assert spend.month_spent_micros("me") == 16_500


# ---------------------------------------------------------------- finding it

def test_greenhouse_links_are_read_through_the_board_api_like_a_scan(setup):
    get = board([("Software Engineer", "2026-12-17T00:00:00Z"), ("Junior Software Engineer", "2026-12-17T00:00:00Z")],
                description="Build things on AWS.")
    out = run(TryRequest(url="https://boards.greenhouse.io/acme/jobs/2"), setup, get=get)
    assert out["title"] == "Junior Software Engineer" and out["company"] == "Acme"
    assert out["url"] == "https://b.example/2"
    assert any("must-have: aws" in s for s in out["signals"])        # the description was read


def test_a_link_plus_pasted_text_uses_the_text_and_the_boards_title_and_place(setup):
    get = board([("Junior Software Engineer", "2026-12-17T00:00:00Z")], description="Board text that should not be used.")
    job = tryit.find_job(TryRequest(url="https://boards.greenhouse.io/acme/jobs/1", text=TEXT), get)
    assert job.title == "Junior Software Engineer" and job.company == "Acme" and job.description == TEXT.strip()
    assert job.key.startswith("greenhouse:acme:")  # the same key a scan uses, so it is the same posting everywhere


def test_a_link_plus_text_still_works_when_the_posting_is_gone_or_the_board_is_down(setup):
    gone = board([("Software Engineer", "2026-12-17T00:00:00Z")])
    job = tryit.find_job(TryRequest(url="https://boards.greenhouse.io/acme/jobs/99", text=TEXT, title="My title"), gone)
    assert job.ats == "web" and job.description == TEXT.strip() and job.url.endswith("/jobs/99")

    def down(url):
        raise ats.BoardError("HTTP 500")

    assert tryit.find_job(TryRequest(url="https://boards.greenhouse.io/acme/jobs/1", text=TEXT), down).description == TEXT.strip()


def test_a_posting_that_is_no_longer_on_the_board_is_explained(setup):
    get = board([("Software Engineer", "2026-12-17T00:00:00Z")])
    with pytest.raises(tryit.TryError, match="not on the board"):
        run(TryRequest(url="https://job-boards.greenhouse.io/acme/jobs/99"), setup, get=get)


@pytest.mark.parametrize("url,expected", [
    ("https://boards.greenhouse.io/acme/jobs/123?gh_src=x", ("greenhouse", "acme", "123")),
    ("https://job-boards.greenhouse.io/acme/jobs/123", ("greenhouse", "acme", "123")),
    ("https://jobs.lever.co/acme/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", ("lever", "acme", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")),
    ("https://jobs.ashbyhq.com/acme/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", ("ashby", "acme", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")),
    ("https://apply.workable.com/tinyco/j/AB12CD34EF/", ("workable", "tinyco", "AB12CD34EF")),
    ("https://jobs.smartrecruiters.com/Acme1/743999000111-software-engineer", ("smartrecruiters", "Acme1", "743999000111")),
    ("https://acme.example/careers/1", None),
    ("https://boards.greenhouse.io/acme", None),
])
def test_board_link_recognition(url, expected):
    assert tryit.board_link(url) == expected


def test_other_links_are_fetched_as_pages(setup):
    seen = []

    def fetch(url):
        seen.append(url)
        return TEXT * 5

    out = run(TryRequest(url="https://acme.example/careers/1", title="Software Engineer"), setup, fetch=fetch)
    assert seen == ["https://acme.example/careers/1"] and out["assessment"]["score"] == 62


def test_pages_with_no_readable_text_ask_for_pasted_text(setup):
    with pytest.raises(tryit.TryError, match="Paste the posting text"):
        run(TryRequest(url="https://acme.example/careers/1"), setup, fetch=lambda url: "Loading...")


def test_request_needs_a_link_or_real_text():
    with pytest.raises(ValueError):
        TryRequest()
    with pytest.raises(ValueError):
        TryRequest(text="too short")
    with pytest.raises(ValueError):
        TryRequest(url="javascript:alert(1)")
    TryRequest(url="https://acme.example/jobs/1")


# ------------------------------------------------------------ fetch safety

def addresses(monkeypatch, *ips):
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port: [(2, 1, 6, "", (ip, 0)) for ip in ips])


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.1.2.3", "192.168.0.5", "172.16.0.9", "169.254.169.254", "0.0.0.0", "::1", "fe80::1"])
def test_internal_addresses_are_refused(monkeypatch, ip):
    addresses(monkeypatch, ip)
    with pytest.raises(tryit.TryError, match="cannot be fetched"):
        tryit.fetch_page_text("https://sneaky.example/job")


def test_a_host_with_one_internal_address_among_public_ones_is_refused(monkeypatch):
    addresses(monkeypatch, "93.184.216.34", "10.0.0.1")
    assert tryit._public_host("mixed.example") is False
    addresses(monkeypatch, "93.184.216.34")
    assert tryit._public_host("example.com") is True


def test_unresolvable_hosts_and_odd_schemes_are_refused(monkeypatch):
    def fail(host, port):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(tryit.TryError):
        tryit.fetch_page_text("https://nope.invalid/x")
    for url in ("file:///etc/passwd", "ftp://example.com/x", "https:///nohost"):
        with pytest.raises(tryit.TryError):
            tryit.fetch_page_text(url)


def test_a_redirect_to_an_internal_address_is_refused(monkeypatch):
    addresses(monkeypatch, "169.254.169.254")
    handler = tryit._CheckedRedirects()
    with pytest.raises(tryit.TryError):
        handler.redirect_request(None, None, 302, "Found", {}, "http://metadata.example/latest")


# --------------------------------------------------------------------- API

def test_try_api_validates_and_limits(client, auth, setup, monkeypatch):
    monkeypatch.setattr(tryit, "run", lambda profile, req, c, m, **kw: {"ok": True, "title": req.title})
    monkeypatch.setattr("boto3.client", lambda *a, **k: object())
    post = lambda body, **kw: client.post("/api/try", json=body, headers=auth(**kw))
    assert post({}).status_code == 422
    assert post({"text": "short"}).status_code == 422
    assert post({"text": TEXT, "title": "SWE"}).json() == {"ok": True, "title": "SWE"}
    assert post({"text": TEXT}, groups=("demo",)).status_code == 403


def test_try_api_daily_limit_and_budget(client, auth, setup, monkeypatch):
    monkeypatch.setattr(tryit, "run", lambda *a, **k: {"ok": True})
    monkeypatch.setattr("boto3.client", lambda *a, **k: object())
    monkeypatch.setenv("MODEL_MONTHLY_BUDGET_USD", "0")
    for _ in range(20):
        assert client.post("/api/try", json={"text": TEXT}, headers=auth()).status_code == 200
    assert client.post("/api/try", json={"text": TEXT}, headers=auth()).status_code == 429
    monkeypatch.setenv("MODEL_MONTHLY_BUDGET_USD", "0.001")
    spend.record("me", {"inputTokens": 10_000})
    r = client.post("/api/try", json={"text": TEXT}, headers=auth())
    assert r.status_code == 429 and "budget" in r.json()["detail"]


def test_try_errors_are_shown_as_422(client, auth, setup, monkeypatch):
    def boom(*a, **k):
        raise tryit.TryError("That page has almost no readable text.")

    monkeypatch.setattr(tryit, "run", boom)
    monkeypatch.setattr("boto3.client", lambda *a, **k: object())
    r = client.post("/api/try", json={"url": "https://acme.example/x"}, headers=auth())
    assert r.status_code == 422 and "almost no readable text" in r.json()["detail"]


# ------------------------------------------------------------ dismiss reasons

def test_dismiss_keeps_the_reason(client, auth, setup):
    from app.models import Posting

    for key in ("greenhouse:a:1", "greenhouse:a:2", "greenhouse:a:3"):
        store.put_posting("me", Posting(postingKey=key, company="A", title="T", url="https://x.test", ats="greenhouse",
                                        score=70, firstSeenAt="2026-12-01T00:00:00Z"))
    r = client.post("/api/postings/greenhouse:a:1/dismiss", json={"reason": "too_senior"}, headers=auth())
    assert r.json()["status"] == "dismissed" and r.json()["dismissReason"] == "too_senior"
    assert client.post("/api/postings/greenhouse:a:2/dismiss", headers=auth()).json()["dismissReason"] == "other"
    assert client.post("/api/postings/greenhouse:a:3/dismiss", json={"reason": "because"}, headers=auth()).status_code == 422
