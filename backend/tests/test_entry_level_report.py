import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import entry_level_report as report  # noqa: E402
from app import store  # noqa: E402
from app.models import Preferences, WatchCompany  # noqa: E402
from jobs import ats  # noqa: E402

NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)


def role(title, days_old=3, place="New York, NY", company="Acme", description="Build things on AWS.", key=None):
    posted = (NOW - timedelta(days=days_old)).isoformat() if days_old is not None else ""
    return ats.Job(key=key or f"greenhouse:acme:{title}:{days_old}", company=company, title=title, url="https://b.example/1",
                   ats="greenhouse", location=place, posted_at=posted, description=description, company_key=f"greenhouse:{company.lower()}")


PREFS = Preferences(targetRoles=["Software Engineer"], locations=["New York, NY"], avoidTitleWords=["senior"],
                    maxPostingAgeDays=7, maxYearsExperience=3)


def test_what_counts_as_entry_level():
    for title in ["Junior Software Engineer", "Software Engineer, New Grad", "Associate Software Engineer", "Software Engineer I",
                  "Software Engineer 1", "Early Career Software Engineer", "University Grad - Software Engineer", "SDE I"]:
        assert report.looks_entry_level(title), title
    for title in ["Software Engineer", "Software Engineer II", "Senior Software Engineer", "Associate Director, Engineering",
                  "Staff Software Engineer I"]:
        assert not report.looks_entry_level(title), title


def test_the_postings_table_is_found_by_name_or_not_at_all():
    names = ["JobCopilot-Data-PipelineC660917D-Y5QYLHHBWS8Y", "JobCopilot-Data-PostingsAB12CD34-XYZ", "JobCopilot-Data-FactsFF00-AAA"]
    assert report.find_postings_table(names) == "JobCopilot-Data-PostingsAB12CD34-XYZ"
    assert report.find_postings_table(names[:1]) is None
    assert report.find_postings_table(names + ["JobCopilot-Data-PostingsOTHER-1"]) is None   # two matches: do not guess


def test_it_follows_the_settings_your_code_has_and_falls_back_for_older_code():
    from types import SimpleNamespace
    old_prefs, old_scout = SimpleNamespace(), SimpleNamespace(MAX_PER_COMPANY=5)
    assert report.per_company(old_prefs, old_scout) == 5 and report.board_share(old_prefs) == 100
    assert report.per_company(SimpleNamespace(perCompany=1), old_scout) == 1
    assert report.board_share(SimpleNamespace(boardShare=60)) == 60


def test_classify_names_the_step_that_stops_a_role():
    seen = {"greenhouse:acme:old:3"}
    assert report.classify(role("Software Engineer", place="Austin, TX"), PREFS, seen, NOW) == "location"
    assert report.classify(role("Product Designer"), PREFS, seen, NOW) == "title"
    assert report.classify(role("Senior Software Engineer"), PREFS, seen, NOW) == "avoid"
    assert report.classify(role("Software Engineer", days_old=60), PREFS, seen, NOW) == "age"
    assert report.classify(role("Software Engineer", key="greenhouse:acme:old:3"), PREFS, seen, NOW) == "seen"
    assert report.classify(role("Software Engineer"), PREFS, seen, NOW) == "candidate"


def test_the_age_table_shows_what_a_longer_limit_would_keep():
    jobs = [role("Junior Software Engineer", d) for d in (2, 20, 50, 100, 300)] + [role("Junior Software Engineer", None)]
    table = report.age_table(jobs, PREFS, NOW)
    assert table[7] == 2 and table[30] == 3 and table[60] == 4 and table[120] == 5 and table[365] == 6   # undated always counts


def test_the_report_runs_end_to_end_and_blames_the_age_limit(monkeypatch, capsys):
    store.put_preferences("me", PREFS.model_copy(update={"watchlist": [WatchCompany(name="Acme", ats="greenhouse", boardToken="acme")]}))
    jobs = [role("Junior Software Engineer", 90, key="g1"), role("New Grad Software Engineer", 110, key="g2"),
            role("Software Engineer II", 2, key="g3"), role("Software Engineer", 1, company="Globex", key="g4"),
            role("Associate Software Engineer", 2, description="Requires 6+ years of experience.", key="g5")]
    monkeypatch.setattr(report, "fetch_all", lambda boards: (jobs, 0))
    monkeypatch.setattr(sys, "argv", ["entry_level_report.py", "--table", "pipeline"])
    report.main()
    out = capsys.readouterr().out
    assert "5 roles on 1 boards" in out and "3 of those look entry-level" in out
    assert "older than your age limit" in out
    assert "7d: 1" in out and "120d: 3" in out          # the two old entry-level roles come back with a longer limit
    assert "asks for 6+ years" in out                   # an entry-level title with a senior requirement is caught after reading
    assert "Step 4: the scoring queue" in out
