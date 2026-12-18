from app.models import Preferences
from jobs.ats import Job
from jobs.filtering import has_avoided_word, is_candidate, location_ok, title_matches


def job(title="Software Engineer", location="New York, NY", workplace=""):
    return Job(key="k", company="Acme", title=title, url="https://x.test/1", ats="greenhouse",
               location=location, workplace=workplace)


def test_title_matching_ignores_punctuation_and_plurals():
    roles = ["Software Engineer", "Full-Stack Engineer"]
    assert title_matches("Software Engineer, Security, Cloud", roles)
    assert title_matches("Senior Software Engineers", roles)
    assert title_matches("Fullstack Developer", roles)
    assert title_matches("Full Stack Software Developer", roles)
    assert not title_matches("Product Designer", roles)
    assert not title_matches("Engineering Manager", roles)


def test_no_target_roles_means_no_title_filter():
    assert title_matches("Anything at all", [])


def test_avoid_words_match_whole_words_only():
    avoid = ["senior", "staff", "vice president"]
    assert has_avoided_word("Senior Software Engineer", avoid)
    assert has_avoided_word("Staff Engineer", avoid)
    assert has_avoided_word("Vice President, Engineering", avoid)
    assert not has_avoided_word("Software Engineer, Seniority Tools", avoid)
    assert not has_avoided_word("Software Engineer", avoid)


def test_location_matches_city_and_aliases():
    prefs = Preferences(locations=["New York, NY"])
    assert location_ok(job(location="New York, NY (HQ)"), prefs)
    assert not location_ok(job(location="Dublin"), prefs)
    assert location_ok(job(location="NYC Office"), Preferences(locations=["NYC"]))


def test_remote_and_unknown_locations_pass():
    prefs = Preferences(locations=["New York, NY"])
    assert location_ok(job(location="Remote - US"), prefs)
    assert location_ok(job(location="Berlin", workplace="remote"), prefs)
    assert location_ok(job(location=""), prefs)


def test_remote_only_preference_drops_office_roles():
    prefs = Preferences(remotePreference="remote", locations=["New York, NY"])
    assert not location_ok(job(workplace="hybrid"), prefs)
    assert not location_ok(job(workplace="onsite"), prefs)
    assert location_ok(job(workplace="remote", location="Anywhere"), prefs)


def test_is_candidate_combines_all_filters():
    prefs = Preferences(targetRoles=["Software Engineer"], locations=["New York, NY"], avoidTitleWords=["senior"])
    assert is_candidate(job(), prefs)
    assert not is_candidate(job(title="Senior Software Engineer"), prefs)
    assert not is_candidate(job(title="Designer"), prefs)
    assert not is_candidate(job(location="Dublin"), prefs)


# ----------------------------------------------------- years and prioritising

import pytest

from jobs.filtering import early_career_title, prioritize, required_years


@pytest.mark.parametrize(
    "text,expected",
    [
        ("5+ years of experience building backend systems", 5),
        ("Minimum 3-5 years experience with Python", 3),
        ("At least 4 yrs of professional experience", 4),
        ("Experience: 7+ years", 7),
        ("3+ years of Python and 6+ years of AWS experience", 6),
        ("For 20 years we have built great products. We are hiring.", 0),
        ("0-2 years of experience", 0),
        ("New grads welcome", 0),
        ("", 0),
    ],
)
def test_required_years(text, expected):
    assert required_years(text) == expected


def test_early_career_titles():
    assert early_career_title("Software Engineer, New Grad")
    assert early_career_title("Junior Backend Developer")
    assert early_career_title("Software Engineer I")
    assert not early_career_title("Software Engineer II")
    assert not early_career_title("Software Engineer")


def mk(key, company_key, title="Software Engineer", posted="2026-12-01", source="watchlist"):
    return Job(key=key, company="C", title=title, url="https://x.test", ats="greenhouse",
               posted_at=posted, source=source, company_key=company_key)


def test_prioritize_round_robins_companies_and_mixes_sources():
    jobs = [mk(f"a{i}", "gh:a", posted=f"2026-12-0{9 - i}") for i in range(5)]
    jobs += [mk("b0", "gh:b"), mk("b1", "gh:b")]
    jobs += [mk(f"d{i}", f"gh:d{i}", source="discovered") for i in range(4)]
    order = [j.key for j in prioritize(jobs, Preferences())]
    # watchlist company a cannot take every slot before b gets one
    assert order.index("b0") < order.index("a2")
    # 3 watchlist then 2 discovered, repeating
    assert [j.source for j in prioritize(jobs, Preferences())][:5] == ["watchlist"] * 3 + ["discovered"] * 2
    assert sorted(order) == sorted(j.key for j in jobs)


def test_prioritize_puts_entry_level_first_only_when_years_are_limited():
    jobs = [mk("new", "gh:a", "Software Engineer", "2026-12-10"), mk("grad", "gh:a", "Software Engineer, New Grad", "2026-12-01")]
    assert [j.key for j in prioritize(jobs, Preferences())] == ["new", "grad"]
    assert [j.key for j in prioritize(jobs, Preferences(maxYearsExperience=2))] == ["grad", "new"]


# ------------------------------------------------------------------ recency

from datetime import datetime, timezone

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def dated(key, posted, company_key="gh:a", **kw):
    return mk(key, company_key, posted=posted, **kw)


def test_posting_age_limit():
    prefs = Preferences(maxPostingAgeDays=7)
    assert is_candidate(dated("a", "2026-12-17T09:00:00-05:00"), prefs, NOW)
    assert is_candidate(dated("b", "2026-12-11T13:00:00+00:00"), prefs, NOW)       # just under 7 days
    assert not is_candidate(dated("c", "2026-12-10T12:00:00+00:00"), prefs, NOW)   # 8 days
    assert is_candidate(dated("d", ""), prefs, NOW)                                # undated web finds stay
    assert is_candidate(dated("e", "garbage"), prefs, NOW)
    assert is_candidate(dated("f", "2026-01-01T00:00:00Z"), Preferences(), NOW)    # no limit set


def test_timezone_naive_dates_are_treated_as_utc():
    prefs = Preferences(maxPostingAgeDays=7)
    assert not is_candidate(dated("a", "2026-12-01T00:00:00"), prefs, NOW)


def test_recent_roles_beat_older_ones_across_companies():
    jobs = [
        dated("old_a", "2026-12-12T10:00:00Z", "gh:a"),
        dated("new_b", "2026-12-18T08:00:00Z", "gh:b"),
        dated("mid_c", "2026-12-15T10:00:00Z", "gh:c"),
        dated("new_a", "2026-12-17T20:00:00Z", "gh:a"),
    ]
    order = [j.key for j in prioritize(jobs, Preferences(), now=NOW)]
    assert order == ["new_b", "new_a", "mid_c", "old_a"]


def test_undated_roles_sit_in_the_middle():
    jobs = [dated("fresh", "2026-12-18T00:00:00Z", "gh:a"), dated("undated", "", "gh:b"),
            dated("stale", "2026-12-10T00:00:00Z", "gh:c")]
    assert [j.key for j in prioritize(jobs, Preferences(), now=NOW)] == ["fresh", "undated", "stale"]
