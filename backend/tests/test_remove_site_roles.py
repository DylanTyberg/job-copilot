import sys
from pathlib import Path

from app import store
from app.models import Outreach, Posting
from jobs import discovery

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import remove_site_roles as remove  # noqa: E402


def _posting(key, url, status="new"):
    return Posting(postingKey=key, company="Acme", title=key, url=url, ats="web", score=70, status=status,
                   firstSeenAt="2026-12-01T10:00:00Z", source="web")


def _seed():
    for key, url, status in [("bi1", "https://builtin.com/job/software-engineer/123", "new"),
                             ("bi2", "https://www.builtin.com/job/456", "dismissed"),
                             ("bi3", "https://builtinnyc.com/job/1", "new"),
                             ("bi4", "https://builtin.com/job/789", "tracked"),
                             ("gem", "https://jobs.gem.com/acme/abc", "new"),
                             ("gh", "https://job-boards.greenhouse.io/acme/jobs/1", "new"),
                             ("evil", "https://notbuiltin.com/job/1", "new"),
                             ("path", "https://example.com/redirect?to=https://builtin.com/x", "new")]:
        posting = _posting(key, url, status)
        store.put_posting("me", posting)
        store.put_outreach("me", Outreach(outreachId=store.outreach_id(key), postingKey=key, company="Acme", title=key,
                                          requestedAt="2026-12-01T00:00:00Z", status="ready"))


def _run(monkeypatch, *flags):
    monkeypatch.setattr(sys, "argv", ["remove_site_roles", "--table", "pipeline", "--postings-table", "postings", *flags])
    remove.main()


def _keys():
    return {p.postingKey for p in store.list_postings("me")}


def test_built_in_is_no_longer_searched_but_gem_still_is():
    assert "builtin.com" not in discovery.WEB_HOSTS and "jobs.gem.com" in discovery.WEB_HOSTS
    assert all("builtin" not in host for _, hosts in discovery.GROUPS for host in hosts)


def test_only_links_on_the_named_site_or_its_subdomains_match():
    assert remove.on_host("https://builtin.com/job/1", ["builtin.com"])
    assert remove.on_host("https://www.builtin.com/job/1", ["builtin.com"])
    assert not remove.on_host("https://notbuiltin.com/job/1", ["builtin.com"])
    assert not remove.on_host("https://example.com/?u=https://builtin.com/x", ["builtin.com"])
    assert not remove.on_host("", ["builtin.com"]) and not remove.on_host("not a url", ["builtin.com"])
    assert remove.on_host("https://builtinnyc.com/job/1", ["builtin.com", "builtinnyc.com"])


def test_a_dry_run_changes_nothing(monkeypatch, capsys):
    _seed()
    before = _keys()
    _run(monkeypatch)
    out = capsys.readouterr().out
    assert "3 are on builtin.com (1 new, 1 dismissed, 1 tracked)" in out
    assert "2 to delete, 1 tracked ones kept" in out and "Dry run" in out
    assert _keys() == before


def test_yes_removes_new_and_dismissed_roles_from_the_site_and_their_drafts_but_not_tracked_or_other_sites(monkeypatch):
    _seed()
    _run(monkeypatch, "--yes")
    assert _keys() == {"bi3", "bi4", "gem", "gh", "evil", "path"}
    assert {r.postingKey for r in store.list_outreach("me")} == {"bi3", "bi4", "gem", "gh", "evil", "path"}


def test_several_hosts_and_tracked_roles_can_be_included(monkeypatch):
    _seed()
    _run(monkeypatch, "--host", "builtin.com", "--host", "builtinnyc.com", "--include-tracked", "--yes")
    assert _keys() == {"gem", "gh", "evil", "path"}
