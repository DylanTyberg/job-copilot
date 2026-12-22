import json
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import dump_scan as dump  # noqa: E402
from app import store  # noqa: E402
from app.models import Preferences, WatchCompany  # noqa: E402
from jobs import ats  # noqa: E402

NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)
PREFS = Preferences(targetRoles=["Software Engineer"], locations=["New York, NY"], avoidTitleWords=["senior"],
                    maxPostingAgeDays=7, remotePreference="onsite")


def role(title, place="New York, NY", days_old=3, description="", detail_url="", key=None, company="Acme"):
    return ats.Job(key=key or f"greenhouse:acme:{title}:{place}", company=company, title=title, url="https://b.example/1",
                   ats="greenhouse", location=place, posted_at=(NOW - timedelta(days=days_old)).isoformat(),
                   description=description, detail_url=detail_url, company_key="greenhouse:acme")


def test_a_location_with_no_city():
    for text in ("Hybrid", "US", "Remote - US", "United States", "Multiple Locations"):
        assert dump.no_city(text), text
    for text in ("New York, NY", "Remote - New York", "", "Hybrid, Austin"):
        assert not dump.no_city(text), text


def test_roles_are_split_by_location_and_described():
    jobs = [
        role("Software Engineer", description="New grads welcome. 0-2 years of experience."),
        role("Senior Software Engineer", description="Lead a team. 8+ years of experience required."),
        role("Software Engineer", place="Austin, TX", key="x1"),
        role("Software Engineer", place="Hybrid", key="x2"),
        role("Backend Engineer", days_old=112, description="Build services."),
        role("Software Engineer, New Grad", days_old=112, description="Great for recent graduates."),
    ]
    kept, dropped = dump.build(jobs, PREFS, set(), {}, NOW, descriptions=False)
    assert [r["title"] for r in kept] == ["Software Engineer", "Senior Software Engineer", "Backend Engineer", "Software Engineer, New Grad"]
    assert [d["location"] for d in dropped] == ["Austin, TX", "Hybrid"]
    assert [d["no_city"] for d in dropped] == [False, True]
    first, second, third, fourth = kept
    assert first["stage"] == "candidate" and first["rule_level"]["label"] == "open" and first["welcome_phrase"] == "New grads"
    assert first["base_points"] > second["base_points"] and "open to new grads" in " ".join(first["signals"])
    assert second["stage"] == "avoid" and second["avoid_words"] == ["senior"]
    assert second["rule_level"]["label"] == "closed" and second["required_years"] == 8
    assert third["stage"] == "age" and third["age_ok"] is False and third["age_days"] == 112.0
    assert fourth["stage"] == "candidate" and fourth["age_ok"] is True and fourth["entry_title"]   # early-career titles are never too old


def test_seen_roles_and_cached_judgements():
    job = role("Software Engineer", description="Build services.")
    kept, _ = dump.build([job], PREFS, {job.key}, {job.key: {"label": "open", "years": 1, "note": "grads", "source": "model", "at": "x"}},
                         NOW, descriptions=False)
    assert kept[0]["stage"] == "seen" and kept[0]["cached_level"]["label"] == "open"
    assert any("open to new grads" in s for s in kept[0]["signals"])


def test_descriptions_are_read_and_failures_are_kept():
    jobs = [role("Software Engineer", detail_url="https://d/1", key="a"), role("Backend Engineer", detail_url="https://d/2", key="b")]

    def get(url):
        if url.endswith("2"):
            raise ats.BoardError("HTTP 500")
        return {"content": "&lt;p&gt;Recent graduates welcome. 1 year of experience.&lt;/p&gt;"}

    kept, _ = dump.build(jobs, PREFS, set(), {}, NOW, get=get, workers=2)
    by_key = {r["key"]: r for r in kept}
    assert "Recent graduates welcome" in by_key["a"]["description"] and by_key["a"]["description_error"] == ""
    assert by_key["b"]["description"] == "" and "HTTP 500" in by_key["b"]["description_error"]


def test_unreadable_boards_are_reported():
    def fetch(name, system, token):
        if token == "bad":
            raise ats.BoardError("board not found (check the board token)")
        return [role("Software Engineer", key=f"{token}:1")]

    jobs, lines = dump.read_boards([("greenhouse:ok", "greenhouse", "ok", "Ok"), ("greenhouse:bad", "greenhouse", "bad", "Bad")], fetch=fetch)
    assert len(jobs) == 1 and jobs[0].company_key == "greenhouse:ok"
    assert lines == [("greenhouse:ok", "Ok", 1, ""), ("greenhouse:bad", "Bad", 0, "board not found (check the board token)")]


def test_files_are_written_and_zipped(tmp_path):
    jobs = [role("Software Engineer", description="New grads welcome."), role("Software Engineer", place="US", key="z")]
    kept, dropped = dump.build(jobs, PREFS, set(), {}, NOW, descriptions=False)
    boards = [("greenhouse:acme", "Acme", 2, "")]
    archive = dump.write_files(tmp_path / "scan-dump-test", PREFS, boards, jobs, kept, dropped, [{"title": "Saved", "score": 80}])
    with zipfile.ZipFile(archive) as bundle:
        names = set(bundle.namelist())
        assert names == {"summary.txt", "roles.jsonl", "roles.csv", "dropped_by_location.csv", "boards.csv", "saved_postings.jsonl"}
        lines = bundle.read("roles.jsonl").decode().splitlines()
        assert json.loads(lines[0])["description"] == "New grads welcome."
        assert "US" in bundle.read("dropped_by_location.csv").decode()
        assert "greenhouse:acme,Acme,2,1," in bundle.read("boards.csv").decode()
        text = bundle.read("summary.txt").decode()
        assert "Dropped by location: 1" in text and "candidate" in text


def test_the_dump_runs_end_to_end(monkeypatch, tmp_path, capsys):
    store.put_preferences("me", PREFS.model_copy(update={"watchlist": [WatchCompany(name="Acme", ats="greenhouse", boardToken="acme")]}))
    jobs = [role("Software Engineer", description="New grads welcome.", key="g1"), role("Software Engineer", place="Hybrid", key="g2")]
    monkeypatch.setattr(dump, "read_boards", lambda boards: (jobs, [("greenhouse:acme", "Acme", 2, "")]))
    monkeypatch.setattr(sys, "argv", ["dump_scan.py", "--table", "pipeline", "--out", str(tmp_path), "--no-descriptions"])
    dump.main()
    out = capsys.readouterr().out
    assert "1 roles passed the location filter, 1 were dropped by it." in out
    (archive,) = tmp_path.glob("scan-dump-*/*.zip")
    with zipfile.ZipFile(archive) as bundle:
        assert json.loads(bundle.read("roles.jsonl").decode().splitlines()[0])["source"] == "watchlist"
