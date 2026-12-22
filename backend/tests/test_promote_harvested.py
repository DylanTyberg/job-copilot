import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import promote_harvested as promote  # noqa: E402
from app import store  # noqa: E402
from app.models import DiscoveredCompany, Preferences, WatchCompany  # noqa: E402


def board(key, hits, origin="harvest", status="active", name=None):
    system, token = key.split(":")
    return DiscoveredCompany(companyKey=key, ats=system, token=token, name=name or token.title(), status=status, origin=origin,
                             firstSeenAt="2026-01-01", lastSeenAt="2026-01-01", hits=hits, sampleTitle="Software Engineer")


def test_only_active_harvested_boards_with_more_than_the_number_asked_for_are_moved_best_first():
    prefs = Preferences(watchlist=[WatchCompany(name="Mine", ats="greenhouse", boardToken="mine")])
    found = [board("ashby:four", 4), board("ashby:three", 3), board("lever:ten", 10), board("ashby:found", 9, origin="search"),
             board("ashby:off", 9, status="ignored"), board("ashby:done", 9, status="watched"), board("greenhouse:Mine", 6)]
    plan = promote.make_plan(prefs, found, 3)
    assert [c.token for c in plan.move] == ["ten", "four"]
    assert [c.token for c in plan.already] == ["Mine"]            # the watchlist match ignores case
    assert plan.left_out == []
    assert [c.token for c in promote.make_plan(prefs, found, 4).move] == ["ten"]


def test_the_watchlist_is_filled_best_first_and_the_rest_are_reported():
    prefs = Preferences(watchlist=[WatchCompany(name=f"W{i}", ats="greenhouse", boardToken=f"w{i}") for i in range(3)])
    found = [board(f"ashby:b{i}", 4 + i) for i in range(5)]
    plan = promote.make_plan(prefs, found, 3, limit=5)
    assert [c.token for c in plan.move] == ["b4", "b3"] and [c.token for c in plan.left_out] == ["b2", "b1", "b0"]
    assert promote.make_plan(prefs, found, 3, limit=3).move == []


def test_the_script_changes_nothing_without_yes_and_moves_boards_with_it(monkeypatch, capsys):
    store.put_preferences("me", Preferences(targetRoles=["Software Engineer"], locations=["New York, NY"], watchlist=[
        WatchCompany(name="Mine", ats="greenhouse", boardToken="mine")]))
    for company in (board("ashby:linear", 12, name="Linear"), board("lever:small", 2), board("greenhouse:mine", 7)):
        store.put_discovered("me", company)
    argv = ["promote_harvested.py", "--table", "pipeline"]
    monkeypatch.setattr(sys, "argv", argv)
    promote.main()
    assert "Nothing was changed" in capsys.readouterr().out
    assert len(store.get_preferences("me").watchlist) == 1

    monkeypatch.setattr(sys, "argv", argv + ["--yes"])
    promote.main()
    prefs = store.get_preferences("me")
    assert [(c.name, c.ats, c.boardToken) for c in prefs.watchlist] == [("Mine", "greenhouse", "mine"), ("Linear", "ashby", "linear")]
    assert prefs.targetRoles == ["Software Engineer"] and prefs.locations == ["New York, NY"]      # nothing else touched
    status = {c.companyKey: c.status for c in store.list_discovered("me")}
    assert status == {"ashby:linear": "watched", "lever:small": "active", "greenhouse:mine": "watched"}
