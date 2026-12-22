import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import add_watchlist  # noqa: E402
from app.models import Preferences, WatchCompany  # noqa: E402
from jobs import ats  # noqa: E402


def entry(name, token, kind="greenhouse", size="startup"):
    return {"name": name, "ats": kind, "boardToken": token, "size": size}


def fake_get(url):
    if "/boards/gone/" in url or "/boards/ghost/" in url or "api.lever.co" in url or "ashbyhq.com" in url and "movedco" not in url:
        raise ats.BoardError("board not found (check the board token)")
    if "ashbyhq.com" in url:
        return {"jobs": [{"id": "a1", "title": "Backend Engineer", "jobUrl": "https://jobs.ashbyhq.com/movedco/a1", "location": "New York, NY", "isListed": True},
                         {"id": "a2", "title": "Designer", "jobUrl": "https://jobs.ashbyhq.com/movedco/a2", "location": "Remote", "isListed": True}]}
    if "/boards/odd/" in url:
        return "not a board"
    jobs = [
        {"id": 1, "title": "Software Engineer", "absolute_url": "https://boards.example/1", "location": {"name": "New York, NY"}, "updated_at": "2026-12-01T00:00:00Z"},
        {"id": 2, "title": "Data Engineer", "absolute_url": "https://boards.example/2", "location": {"name": "Austin, TX"}, "updated_at": "2026-12-01T00:00:00Z"},
    ]
    if "/boards/remoteonly/" in url:
        jobs = jobs[1:]
    if "/boards/dmv/" in url:
        places = ["Arlington, VA", "Washington, DC", "Seattle, Washington", "Arlington, TX", "Bethesda, MD", "Nevada, USA", "Washington D.C."]
        jobs = [{"id": n, "title": "Engineer", "absolute_url": f"https://boards.example/{n}", "location": {"name": place}, "updated_at": "2026-12-01T00:00:00Z"} for n, place in enumerate(places)]
    return {"jobs": jobs}


def test_check_reports_live_dead_and_odd_boards():
    live = add_watchlist.check(entry("Acme", "acme"), fake_get)
    assert live["ok"] and live["jobs"] == 2 and live["nyc"] == 1 and live["dmv"] == 0
    far = add_watchlist.check(entry("Far", "remoteonly"), fake_get)
    assert far["nyc"] == 0 and far["dmv"] == 0
    gone = add_watchlist.check(entry("Ghost", "gone"), fake_get)
    assert not gone["ok"] and "not found" in gone["error"]
    assert not add_watchlist.check(entry("Odd", "odd"), fake_get, sleep=lambda s: None)["ok"]
    bad = add_watchlist.check(entry("Bad", "has space"), fake_get)
    assert not bad["ok"] and "token" in bad["error"]


def test_a_board_that_moved_is_found_on_another_system_and_flagged():
    found = add_watchlist.check(entry("MovedCo", "movedco", "greenhouse"), lambda url: (_ for _ in ()).throw(ats.BoardError("board not found (check the board token)")) if "greenhouse" in url else fake_get(url))
    assert found["ok"] and found["ats"] == "ashby" and found["boardToken"] == "movedco"
    assert found["moved_from"] == "greenhouse:movedco" and "Backend Engineer" in found["sample"] and found["nyc"] == 1


def test_the_company_name_is_tried_as_another_token():
    def get(url):
        if "/boards/andurilindustries/" in url:
            return {"jobs": [{"id": 1, "title": "Software Engineer", "absolute_url": "https://boards.example/1", "location": {"name": "Reston, VA"}, "updated_at": "2026-12-01T00:00:00Z"}]}
        raise ats.BoardError("board not found (check the board token)")

    found = add_watchlist.check(entry("AndurilIndustries", "anduril"), get)
    assert found["ok"] and found["boardToken"] == "andurilindustries" and found["moved_from"] == "greenhouse:anduril" and found["dmv"] == 1


def test_a_board_found_nowhere_stays_not_found_and_other_failures_are_not_retried_elsewhere():
    gone = add_watchlist.check(entry("Ghost", "gone"), fake_get)
    assert not gone["ok"] and not gone["moved_from"] and "not found" in gone["error"]
    calls = []

    def down(url):
        calls.append(url)
        raise ats.BoardError("HTTP 503")

    result = add_watchlist.check(entry("Acme", "acme"), down, sleep=lambda s: None)
    assert result["unreachable"] and not result["moved_from"]
    assert all("greenhouse" in url for url in calls)   # a server error is retried on the same board only


def test_the_dc_area_is_counted_without_catching_other_washingtons_or_arlingtons():
    found = add_watchlist.check(entry("Gov", "dmv"), fake_get)
    assert found["dmv"] == 4 and found["nyc"] == 0   # Arlington VA, Washington DC, Bethesda MD, Washington D.C.


def test_merge_keeps_existing_entries_and_skips_duplicates():
    existing = [WatchCompany(name="Stripe", ats="greenhouse", boardToken="stripe")]
    found = [entry("Stripe", "STRIPE"), entry("Acme", "acme"), entry("Acme again", "ACME"), entry("Notion", "notion", "ashby")]
    merged, skipped = add_watchlist.merge(existing, found)
    assert [c.name for c in merged] == ["Stripe", "Acme", "Notion"]
    assert merged[0] is existing[0] and skipped == []


def test_merge_stops_at_the_limit_and_names_what_did_not_fit():
    merged, skipped = add_watchlist.merge([], [entry(f"Co{i}", f"co{i}") for i in range(5)], limit=3)
    assert len(merged) == 3 and skipped == ["Co3", "Co4"]


def test_the_watchlist_can_hold_1000_and_no_more():
    many = [{"name": f"Co{i}", "ats": "greenhouse", "boardToken": f"co{i}"} for i in range(1000)]
    assert len(Preferences(watchlist=many).watchlist) == 1000
    with pytest.raises(ValueError):
        Preferences(watchlist=many + [many[0]])


def test_a_full_watchlist_of_long_names_stays_far_below_the_dynamodb_item_limit():
    longest = [{"name": "N" * 80, "ats": "greenhouse", "boardToken": "t" * 80} for _ in range(1000)]
    size = len(json.dumps(Preferences(watchlist=longest).model_dump()))
    assert size < 350_000      # the item limit is 400 KB, and everything else in preferences is small


def test_the_seed_list_is_well_formed_and_balanced():
    items = json.loads((Path(__file__).resolve().parent.parent / "seed" / "watchlist.json").read_text())
    assert 150 <= len(items) <= 300
    keys = [(i["ats"], i["boardToken"].lower()) for i in items]
    assert len(keys) == len(set(keys)), "a board is listed twice"
    assert {i["ats"] for i in items} <= {"greenhouse", "lever", "ashby"}
    for i in items:
        assert i["name"].strip() and i["size"] in {"startup", "mid", "large"}
        WatchCompany(name=i["name"], ats=i["ats"], boardToken=i["boardToken"])
    sizes = [i["size"] for i in items]
    assert sizes.count("large") < sizes.count("mid") and sizes.count("large") < sizes.count("startup")
