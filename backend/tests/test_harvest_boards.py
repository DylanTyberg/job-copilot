import json
import sys
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import harvest_boards as harvest  # noqa: E402
from app import store  # noqa: E402
from app.models import DiscoveredCompany, Preferences, WatchCompany  # noqa: E402
from jobs import ats  # noqa: E402

NOW = "2026-12-21T12:00:00+00:00"
PREFS = Preferences(targetRoles=["Software Engineer"], locations=["New York, NY"], avoidTitleWords=["senior", "staff"], broadTitles=True)


def job(title, place="New York, NY", company="", token="acme"):
    return ats.Job(key=f"greenhouse:{token}:{title}", company=company, title=title, url=f"https://b.example/{token}", ats="greenhouse",
                   location=place, posted_at=(datetime(2026, 12, 21, tzinfo=timezone.utc) - timedelta(days=300)).isoformat())


# ------------------------------------------------------------ the index

def test_it_reads_board_names_from_addresses():
    found: dict = {}
    for url in ["https://boards.greenhouse.io/Acme/jobs/123", "https://boards.greenhouse.io/acme", "https://jobs.lever.co/globex/abc",
                "https://jobs.ashbyhq.com/linear", "https://jobs.ashbyhq.com/", "https://boards.greenhouse.io/embed/job_app?for=initech&token=1",
                "https://job-boards.greenhouse.io/123456", "https://example.com/acme", "https://jobs.lever.co/x"]:
        harvest.add_slug(found, url)
    assert found == {("greenhouse", "acme"): "Acme", ("lever", "globex"): "globex", ("ashby", "linear"): "linear",
                     ("greenhouse", "initech"): "initech"}


def test_pages_are_spread_across_the_index():
    assert harvest.choose_pages(5, 0) == [0, 1, 2, 3, 4]
    assert harvest.choose_pages(5, 10) == [0, 1, 2, 3, 4]
    five = harvest.choose_pages(1000, 5)
    assert len(five) == 5 and five[0] == 0 and five[-1] == 999
    spread = harvest.choose_pages(3000, 200)
    assert len(spread) == 200 and spread[0] == 0 and spread[-1] == 2999
    assert harvest.choose_pages(0, 10) == [] and harvest.choose_pages(50, 1) == [0]


def fake_index(pages_by_host):
    seen = []

    def get(url):
        seen.append(url)
        if url.endswith("collinfo.json"):
            return json.dumps([{"id": "CC-MAIN-2026-51"}, {"id": "CC-MAIN-2026-47"}, {"id": "CC-MAIN-2026-43"}])
        host = next(h for h in pages_by_host if f"url={h.replace('/', '%2F')}%2F%2A" in url or f"url={h}%2F%2A" in url)
        if "showNumPages" in url:
            return json.dumps({"pages": len(pages_by_host[host]), "pageSize": 5, "blocks": 9})
        page = int(url.split("page=")[1].split("&")[0])
        return "\n".join(json.dumps({"url": u}) for u in pages_by_host[host][page]) + "\nnot json\n"

    return get, seen


def test_it_reads_the_newest_crawls_and_every_site():
    pages = {"boards.greenhouse.io": [["https://boards.greenhouse.io/acme/jobs/1"], ["https://boards.greenhouse.io/globex/jobs/2"]],
             "job-boards.greenhouse.io": [["https://job-boards.greenhouse.io/initech"]],
             "jobs.lever.co": [["https://jobs.lever.co/hooli/1"]], "jobs.ashbyhq.com": [["https://jobs.ashbyhq.com/linear"]]}
    get, seen = fake_index(pages)
    assert harvest.latest_crawls(2, get) == ["CC-MAIN-2026-51", "CC-MAIN-2026-47"]
    found, coverage = harvest.crawl_slugs(["CC-MAIN-2026-51"], 0, 0, get, sleep=lambda s: None, say=lambda *a: None)
    assert sorted(found.values()) == ["acme", "globex", "hooli", "initech", "linear"]
    assert coverage == {"pages_read": 5, "pages_total": 5, "ranges_failed": 0}
    assert all("fl=url" in u and "output=json" in u for u in seen if "collinfo" not in u)


def test_a_site_that_fails_is_skipped_and_the_rest_are_kept():
    def get(url):
        if "ashbyhq" in url:
            raise RuntimeError("index is down")
        if "showNumPages" in url:
            return json.dumps({"pages": 1})
        return json.dumps({"url": "https://jobs.lever.co/hooli/1" if "lever" in url else "https://boards.greenhouse.io/acme/jobs/1"})

    said = []
    found, _ = harvest.crawl_slugs(["CC-MAIN-2026-51"], 0, 0, get, sleep=lambda s: None, say=said.append)
    assert sorted(found.values()) == ["acme", "hooli"] and any("could not read the index" in m for m in said)


def test_a_busy_index_is_retried_with_waits_and_a_hard_error_is_not():
    calls = []

    def busy_then_ok(url):
        calls.append(url)
        if len(calls) < 3:
            raise urllib.error.HTTPError(url, 503, "Slow Down", {}, None)
        return "ok"

    waits = []
    assert harvest.polite_get("u", busy_then_ok, waits.append) == "ok" and waits == [3, 10]

    def forbidden(url):
        raise urllib.error.HTTPError(url, 403, "no", {}, None)

    with pytest.raises(urllib.error.HTTPError):
        harvest.polite_get("u", forbidden, lambda s: None)


def test_names_come_from_a_file(tmp_path):
    path = tmp_path / "boards.txt"
    path.write_text("# my list\nhttps://jobs.ashbyhq.com/Linear\ngreenhouse:acme\nlever hooli\n\nnonsense\ngreenhouse:1\n")
    assert harvest.slugs_from_file(str(path)) == {("ashby", "linear"): "Linear", ("greenhouse", "acme"): "acme", ("lever", "hooli"): "hooli"}


# ------------------------------------------------------------ the boards

def test_a_board_counts_the_roles_that_fit_and_ignores_age():
    def fetch(name, system, token):
        return [job("Software Engineer, New Grad", company="Acme Inc"), job("Backend Engineer"), job("Staff Software Engineer"),
                job("Software Engineer", place="Austin, TX"), job("Account Executive")]

    result = harvest.check_board("greenhouse", "acme", PREFS, fetch)
    assert (result.name, result.total, result.fits, result.early) == ("Acme Inc", 5, 2, 1)
    assert result.sample_title == "Software Engineer, New Grad" and result.error == ""


def test_names_for_boards_that_report_none_are_made_from_the_token():
    assert harvest.check_board("ashby", "big-corp", PREFS, lambda n, s, t: [job("Software Engineer")]).name == "Big Corp"


def test_gone_boards_unreachable_boards_and_retries():
    def gone(name, system, token):
        raise ats.BoardError("board not found (check the board token)")

    assert harvest.check_board("lever", "x", PREFS, gone).error == "gone"
    tries = []

    def flaky(name, system, token):
        tries.append(1)
        if len(tries) < 3:
            raise ats.BoardError("HTTP 503")
        return [job("Software Engineer")]

    waits = []
    assert harvest.check_board("lever", "x", PREFS, flaky, waits.append).fits == 1 and waits == [1, 4]

    def always(name, system, token):
        raise ats.BoardError("HTTP 503")

    assert harvest.check_board("lever", "x", PREFS, always, lambda s: None).error == "HTTP 503"


# ------------------------------------------------------------ the plan

def company(key, status="active", note="", origin="harvest", hits=1):
    system, token = key.split(":")
    return DiscoveredCompany(companyKey=key, ats=system, token=token, name=token.title(), status=status, note=note, origin=origin,
                             firstSeenAt="2026-01-01", lastSeenAt="2026-01-01", hits=hits)


def check(system, token, fits=0, early=0, error="", name=None):
    return harvest.Check(system, token, name or token.title(), total=10, fits=fits, early=early, error=error, sample_title="Software Engineer")


def test_new_boards_with_fitting_roles_are_added_best_first_up_to_the_limit():
    checks = [check("greenhouse", "a", fits=1), check("greenhouse", "b", fits=5), check("lever", "c", fits=2, early=1),
              check("ashby", "d"), check("ashby", "e", error="gone"), check("ashby", "f", error="HTTP 500")]
    plan = harvest.make_plan(checks, {}, NOW, 1, 3)
    assert [c.token for c in plan.add] == ["c", "b", "a"]          # early-career roles first, then most roles
    assert plan.skipped_empty == 1 and plan.gone == 1 and plan.unreachable == 1
    assert all(c.origin == "harvest" and c.status == "active" for c in plan.add)
    assert [c.token for c in harvest.make_plan(checks, {}, NOW, 1, 2).add] == ["c", "b"]
    assert [c.token for c in harvest.make_plan(checks, {}, NOW, 3, 9).add] == ["b"]


def test_a_recheck_turns_boards_off_and_back_on_and_never_touches_other_origins():
    existing = {k.lower(): c for k, c in {
        "greenhouse:emptied": company("greenhouse:emptied"), "greenhouse:revived": company("greenhouse:revived", "ignored", harvest.AUTO_OFF),
        "greenhouse:mine": company("greenhouse:mine", "ignored", "ignored by you"), "greenhouse:busy": company("greenhouse:busy", hits=2),
        "greenhouse:found": company("greenhouse:found", origin="search"), "greenhouse:vanished": company("greenhouse:vanished")}.items()}
    checks = [check("greenhouse", "emptied"), check("greenhouse", "revived", fits=3), check("greenhouse", "mine", fits=3),
              check("greenhouse", "busy", fits=7), check("greenhouse", "found"), check("greenhouse", "vanished", error="gone")]
    plan = harvest.make_plan(checks, existing, NOW, 1, 99)
    by = {c.token: c for c in plan.update}
    assert plan.add == [] and set(by) == {"emptied", "revived", "busy", "vanished"}
    assert (by["emptied"].status, by["emptied"].note) == ("ignored", harvest.AUTO_OFF)
    assert (by["revived"].status, by["revived"].note, by["revived"].hits) == ("active", "", 3)
    assert by["busy"].status == "active" and by["busy"].hits == 7
    assert (by["vanished"].status, by["vanished"].note) == ("ignored", "Board not found")


def test_the_report_says_how_much_of_the_index_was_read():
    checks = [check("greenhouse", "b", fits=5)]
    plan = harvest.make_plan(checks, {}, NOW, 1, 10)
    text = harvest.report(checks, plan, 40, {"pages_read": 100, "pages_total": 800}, 0, 10)
    assert "100 of 800 pages (12%)" in text and "To add: 1 boards (1 greenhouse, 0 lever, 0 ashby)" in text and "B " in text


# ------------------------------------------------------------ end to end

def test_the_script_runs_end_to_end_and_saves_only_with_yes(monkeypatch, tmp_path, capsys):
    store.put_preferences("me", PREFS.model_copy(update={"watchlist": [WatchCompany(name="Acme", ats="greenhouse", boardToken="acme")]}))
    store.put_discovered("me", company("lever:old", origin="search"))
    slugs = tmp_path / "slugs.json"
    pages = {"boards.greenhouse.io": [["https://boards.greenhouse.io/acme/jobs/1", "https://boards.greenhouse.io/newco/jobs/2"]],
             "job-boards.greenhouse.io": [[]], "jobs.lever.co": [["https://jobs.lever.co/old/1", "https://jobs.lever.co/emptyco/1"]],
             "jobs.ashbyhq.com": [["https://jobs.ashbyhq.com/startup"]]}
    get, _ = fake_index(pages)
    monkeypatch.setattr(harvest, "polite_get", get)
    boards = {"newco": [job("Software Engineer, New Grad", token="newco")], "emptyco": [job("Software Engineer", place="Austin, TX")],
              "startup": [job("Backend Engineer", token="startup")]}
    monkeypatch.setattr(harvest.ats, "fetch_company", lambda name, system, token, get=None: boards[token])
    argv = ["harvest_boards.py", "--table", "pipeline", "--slugs-file", str(slugs), "--max-pages", "0", "--pause", "0"]
    monkeypatch.setattr(sys, "argv", argv)
    harvest.main()
    out = capsys.readouterr().out
    assert "To add: 2 boards" in out and "Nothing was saved" in out
    assert {c.companyKey for c in store.list_discovered("me")} == {"lever:old"}
    assert json.loads(slugs.read_text())["slugs"]

    monkeypatch.setattr(sys, "argv", argv + ["--skip-crawl", "--yes"])
    harvest.main()
    saved = {c.companyKey: c for c in store.list_discovered("me")}
    assert set(saved) == {"lever:old", "greenhouse:newco", "ashby:startup"}
    assert saved["greenhouse:newco"].origin == "harvest" and saved["lever:old"].origin == "search"



# ------------------------------------------------------------ certificate problems

def _certificate_failure(url):
    import ssl

    raise urllib.error.URLError(ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate has expired"))


def test_a_certificate_error_is_not_retried_and_explains_itself(monkeypatch, capsys):
    waits = []
    with pytest.raises(urllib.error.URLError):
        harvest.polite_get("https://index.commoncrawl.org/collinfo.json", _certificate_failure, waits.append)
    assert waits == []                                      # no waiting for something waiting cannot fix

    monkeypatch.setattr(harvest, "polite_get", _certificate_failure)
    monkeypatch.setattr(sys, "argv", ["harvest_boards.py", "--table", "pipeline", "--slugs-file", "unused.json"])
    store.put_preferences("me", PREFS)
    with pytest.raises(SystemExit) as stopped:
        harvest.main()
    message = str(stopped.value)
    assert "certificate has expired" in message and "--from-file" in message and "clock" in message and "certifi" in message


def test_one_site_failing_on_a_certificate_stops_the_crawl_instead_of_repeating_the_error():
    with pytest.raises(urllib.error.URLError):
        harvest.crawl_slugs(["CC-MAIN-2026-51"], 0, 0, _certificate_failure, sleep=lambda s: None, say=lambda *a: None)


def test_other_network_errors_are_still_skipped_per_site():
    def get(url):
        raise urllib.error.URLError("connection reset")

    found, _ = harvest.crawl_slugs(["CC-MAIN-2026-51"], 0, 0, get, sleep=lambda s: None, say=lambda *a: None)
    assert found == {}


# ------------------------------------------------------------ sites too big to count, and sites with nothing

def _http(url, code):
    return urllib.error.HTTPError(url, code, "x", {}, None)


def big_site(names_by_prefix, too_big=("",), too_big_two=("a",)):
    """An index where counting pages for the whole site (or for the one-letter prefixes in too_big_two) times out."""
    calls = []

    def get(url):
        calls.append(url)
        from urllib.parse import parse_qs, urlparse

        query = parse_qs(urlparse(url).query)
        pattern = query["url"][0]                       # jobs.lever.co/a*
        prefix = pattern.split("/", 1)[1][:-1]
        if prefix in too_big or (len(prefix) == 1 and prefix in too_big_two):
            raise _http(url, 504)
        names = names_by_prefix.get(prefix)
        if names is None:
            raise _http(url, 404)                       # nothing there
        if "showNumPages" in query:
            return json.dumps({"pages": 1})
        return "\n".join(json.dumps({"url": f"https://jobs.lever.co/{n}/1"}) for n in names)

    return get, calls


def test_a_site_that_times_out_is_read_one_starting_letter_at_a_time():
    get, calls = big_site({"b": ["bigco", "bold"], "z": ["zed"], "aa": ["aardvark"], "ab": ["abacus"]})
    said = []
    found, coverage = harvest.crawl_slugs(["CC-MAIN-2026-51", "CC-MAIN-2026-47"], 0, 0, get, sleep=lambda s: None, say=said.append)
    lever = {t for (s, _), t in found.items() if s == "lever"}
    assert lever == {"bigco", "bold", "zed", "aardvark", "abacus"}          # "a" timed out, so it was read as "aa", "ab", ...
    assert any("one starting letter at a time" in m for m in said) and any("trying two letters" in m for m in said)
    whole = [u for u in calls if "url=jobs.lever.co%2F%2A" in u]
    assert len(whole) == 1                                                   # the second crawl went straight to letters
    assert coverage["ranges_failed"] == 0


def test_a_404_means_the_index_has_nothing_not_that_it_failed():
    def get(url):
        raise _http(url, 404)

    said = []
    found, coverage = harvest.crawl_slugs(["CC-MAIN-2026-51"], 0, 0, get, sleep=lambda s: None, say=said.append)
    assert found == {} and coverage == {"pages_read": 0, "pages_total": 0, "ranges_failed": 0}
    assert not any("could not read" in m for m in said)


def test_by_letter_skips_the_whole_site_attempt_and_spreads_the_page_limit():
    get, calls = big_site({"b": ["bigco"]}, too_big=(), too_big_two=())
    found, _ = harvest.crawl_slugs(["CC-MAIN-2026-51"], 72, 0, get, sleep=lambda s: None, say=lambda *a: None, by_letter=True)
    assert "bigco" in found.values()
    assert not any("url=jobs.lever.co%2F%2A" in u for u in calls)
    assert len(calls) > 4 * 36                                               # every site, every letter


def test_a_stopped_run_still_reports_a_share_of_the_index_that_makes_sense():
    reads = []

    def get(url):
        if "showNumPages" in url:
            return json.dumps({"pages": 4})
        reads.append(url)
        if len(reads) == 3:
            raise KeyboardInterrupt
        return json.dumps({"url": "https://jobs.ashbyhq.com/linear"})

    found, coverage = harvest.crawl_slugs(["CC-MAIN-2026-51"], 0, 0, get, sleep=lambda s: None, say=lambda *a: None)
    assert coverage["pages_read"] == 2 and coverage["pages_total"] >= coverage["pages_read"] and "linear" in found.values()
