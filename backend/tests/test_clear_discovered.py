import importlib.util
import sys
from pathlib import Path

from app import store
from app.models import DiscoveredCompany

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "clear_discovered.py"


def _load():
    spec = importlib.util.spec_from_file_location("clear_discovered", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed():
    for name, status in (("alpha", "active"), ("beta", "active"), ("gamma", "ignored"), ("delta", "watched")):
        store.put_discovered("me", DiscoveredCompany(
            companyKey=f"greenhouse:{name}", ats="greenhouse", token=name, name=name.title(), status=status,
            firstSeenAt="2026-12-01T00:00:00Z", lastSeenAt="2026-12-02T00:00:00Z"))
    store.put_cursor("me", 7)


def _run(monkeypatch, *flags):
    monkeypatch.setattr(sys, "argv", ["clear_discovered", "--pipeline-table", "pipeline", *flags])
    _load().main()


def _names():
    return {c.token for c in store.list_discovered("me")}


def test_a_dry_run_changes_nothing(monkeypatch, capsys):
    _seed()
    _run(monkeypatch)
    out = capsys.readouterr().out
    assert "4 companies in the list (2 active, 1 watched, 1 ignored): 2 to delete, 2 to keep." in out and "Dry run" in out
    assert _names() == {"alpha", "beta", "gamma", "delta"} and store.get_cursor("me") == 7


def test_by_default_only_undecided_companies_go(monkeypatch):
    _seed()
    _run(monkeypatch, "--yes")
    assert _names() == {"gamma", "delta"}      # ignored ones stay so they do not come back; watched ones stay
    assert store.get_cursor("me") == 7


def test_options_widen_the_clear(monkeypatch):
    _seed()
    _run(monkeypatch, "--yes", "--include-ignored")
    assert _names() == {"delta"}
    _seed()
    _run(monkeypatch, "--yes", "--all", "--reset-cursor")
    assert _names() == set() and store.get_cursor("me") == 0


def test_other_profiles_and_postings_are_not_touched(monkeypatch):
    _seed()
    store.put_discovered("someone-else", DiscoveredCompany(
        companyKey="greenhouse:alpha", ats="greenhouse", token="alpha", name="Alpha", firstSeenAt="2026-12-01T00:00:00Z",
        lastSeenAt="2026-12-02T00:00:00Z"))
    _run(monkeypatch, "--yes", "--all")
    assert len(store.list_discovered("someone-else")) == 1
