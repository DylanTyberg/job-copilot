import json
import re
import runpy
import sys
from pathlib import Path

import pytest

from app import store
from app.models import Preferences

SEED = Path(__file__).resolve().parent.parent / "seed" / "preferences.json"
SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "seed_preferences.py"


def test_seed_file_is_valid_and_tokens_look_right():
    prefs = Preferences(**json.loads(SEED.read_text()))
    assert prefs.watchlist and prefs.targetRoles
    for company in prefs.watchlist:
        assert company.ats in ("greenhouse", "lever", "ashby")
        assert re.fullmatch(r"[A-Za-z0-9._-]{1,80}", company.boardToken)


def test_script_writes_preferences(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["seed_preferences.py", "--table", "pipeline"])
    runpy.run_path(str(SCRIPT), run_name="__main__")
    assert "Saved preferences for 'me'" in capsys.readouterr().out
    saved = store.get_preferences("me")
    assert len(saved.watchlist) == 12 and "senior" in saved.avoidTitleWords


def test_seed_includes_search_tuning_fields_without_personal_details():
    prefs = Preferences(**json.loads(SEED.read_text()))
    assert prefs.profile and prefs.mustHave and prefs.niceToHave and prefs.avoidKeywords
    assert "@" not in prefs.profile and "845" not in prefs.profile


def test_merge_fills_only_empty_tuning_fields_and_keeps_everything_else(monkeypatch, capsys):
    store.put_preferences("me", Preferences(
        targetRoles=["My Own Role"], notes="mine", mustHave=["Rust"], watchlist=[]))
    monkeypatch.setattr(sys, "argv", ["seed_preferences.py", "--table", "pipeline", "--merge"])
    runpy.run_path(str(SCRIPT), run_name="__main__")
    out = capsys.readouterr().out
    saved = store.get_preferences("me")
    assert saved.targetRoles == ["My Own Role"] and saved.notes == "mine" and saved.watchlist == []   # untouched
    assert saved.mustHave == ["Rust"]                                    # you had set this one
    assert saved.profile.startswith("Recent computer science graduate") and saved.avoidKeywords
    assert "profile" in out and "mustHave" not in out


FACTS_SEED = SEED.parent / "facts.json"
FACTS_SCRIPT = SCRIPT.parent / "seed_facts.py"


def test_facts_seed_is_valid_and_small_enough_for_the_prompt():
    from app.models import FactInput

    items = [FactInput(**i) for i in json.loads(FACTS_SEED.read_text(encoding="utf-8"))]
    assert 15 <= len(items) <= 40
    assert len({(i.type, i.title) for i in items}) == len(items)
    text = " ".join(i.text + i.details for i in items)
    # nothing personal beyond what is already public in the resume's project links
    assert "@" not in text and "845" not in text


def test_facts_script_is_idempotent(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["seed_facts.py", "--table", "facts"])
    runpy.run_path(str(FACTS_SCRIPT), run_name="__main__")
    first = len(store.list_facts("me"))
    assert first == len(json.loads(FACTS_SEED.read_text(encoding="utf-8")))
    assert f"{first} added, 0 already there" in capsys.readouterr().out
    runpy.run_path(str(FACTS_SCRIPT), run_name="__main__")
    assert len(store.list_facts("me")) == first
    assert f"0 added, {first} already there" in capsys.readouterr().out
