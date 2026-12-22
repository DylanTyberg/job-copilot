import importlib.util
import sys
from pathlib import Path

from app import store
from app.models import Outreach, Posting

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "clear_roles.py"


def _load():
    spec = importlib.util.spec_from_file_location("clear_roles", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _posting(key, status="new", seen="2026-12-01T10:00:00Z"):
    return Posting(postingKey=key, company="Acme", title=key, url="https://x.test", ats="greenhouse",
                   score=80, status=status, firstSeenAt=seen)


def _seed():
    for p in (_posting("new1"), _posting("dis1", "dismissed"), _posting("trk1", "tracked"),
              _posting("late", seen="2026-12-15T10:00:00Z")):
        store.put_posting("me", p)
        store.put_outreach("me", Outreach(outreachId=store.outreach_id(p.postingKey), postingKey=p.postingKey,
                                          company="Acme", title=p.title, requestedAt="2026-12-01T00:00:00Z",
                                          status="ready"))


def _run(monkeypatch, *flags):
    monkeypatch.setattr(sys, "argv", ["clear_roles", "--postings-table", "postings", "--pipeline-table", "pipeline", *flags])
    _load().main()


def _keys():
    return {p.postingKey for p in store.list_postings("me")}


def test_dry_run_changes_nothing(monkeypatch, capsys):
    _seed()
    _run(monkeypatch)
    assert _keys() == {"new1", "dis1", "trk1", "late"}
    assert len(store.list_outreach("me")) == 4
    assert "Dry run" in capsys.readouterr().out


def test_default_keeps_tracked_and_removes_matching_outreach(monkeypatch):
    _seed()
    _run(monkeypatch, "--yes")
    assert _keys() == {"trk1"}
    assert [r.postingKey for r in store.list_outreach("me")] == ["trk1"]


def test_keep_dismissed_and_before(monkeypatch):
    _seed()
    _run(monkeypatch, "--yes", "--keep-dismissed", "--before", "2026-12-10")
    assert _keys() == {"dis1", "trk1", "late"}


def test_include_tracked(monkeypatch):
    _seed()
    _run(monkeypatch, "--yes", "--include-tracked")
    assert _keys() == set()
