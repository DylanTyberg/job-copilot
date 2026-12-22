from app.models import Preferences
from jobs import filtering
from jobs.ats import Job
from jobs.filtering import has_avoided_word, is_candidate, location_ok, reject_reason, title_matches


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
    assert location_ok(job(location="NYC"), prefs)
    assert location_ok(job(location="Brooklyn, NY"), prefs)
    assert location_ok(job(location="San Francisco; New York City"), prefs)
    assert not location_ok(job(location="Dublin"), prefs)
    assert not location_ok(job(location="Buffalo, NY"), prefs)
    assert not location_ok(job(location="New Yorker Street, Austin"), prefs)
    assert location_ok(job(location="NYC Office"), Preferences(locations=["NYC"]))
    assert location_ok(job(location="Manhattan"), Preferences(locations=["NYC"]))


def test_remote_roles_are_dropped_unless_you_want_remote():
    only_ny = Preferences(locations=["New York, NY"])
    assert not location_ok(job(location="Remote - US"), only_ny)
    assert not location_ok(job(location="Berlin", workplace="remote"), only_ny)
    assert not location_ok(job(location="Remote - US"), Preferences(locations=["New York, NY", "Remote (US)"], remotePreference="onsite"))
    assert location_ok(job(location="Remote - New York"), only_ny)  # remote, but based where you want to be


def test_remote_us_passes_when_you_list_remote_but_other_countries_do_not():
    prefs = Preferences(locations=["New York, NY", "Remote (US)"])
    assert location_ok(job(location="Remote - US"), prefs)
    assert location_ok(job(location="Remote"), prefs)
    assert location_ok(job(location="Anywhere", workplace="remote"), prefs)
    assert location_ok(job(location="Remote, US or Canada"), prefs)
    assert not location_ok(job(location="Remote - Canada"), prefs)
    assert not location_ok(job(location="Remote, EMEA"), prefs)
    assert not location_ok(job(location="London", workplace="remote"), prefs)


def test_unknown_location_and_no_locations_listed_pass():
    assert location_ok(job(location=""), Preferences(locations=["New York, NY"]))
    assert location_ok(job(location="Dublin"), Preferences())
    assert location_ok(job(location="Remote - Canada"), Preferences())


def test_remote_only_preference_drops_office_roles():
    prefs = Preferences(remotePreference="remote", locations=["New York, NY"])
    assert not location_ok(job(workplace="hybrid"), prefs)
    assert not location_ok(job(workplace="onsite"), prefs)
    assert location_ok(job(workplace="remote", location="Anywhere"), prefs)
    assert not location_ok(job(workplace="remote", location="Remote - India"), prefs)


def test_is_candidate_combines_all_filters():
    prefs = Preferences(targetRoles=["Software Engineer"], locations=["New York, NY"], avoidTitleWords=["senior"])
    assert is_candidate(job(), prefs)
    assert not is_candidate(job(title="Senior Software Engineer"), prefs)
    assert not is_candidate(job(title="Designer"), prefs)
    assert not is_candidate(job(location="Dublin"), prefs)


# ------------------------------------------------------------- years required

import pytest

from jobs.filtering import required_years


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


def mk(key, company_key, title="Software Engineer", posted="2026-12-01", source="watchlist"):
    return Job(key=key, company="C", title=title, url="https://x.test", ats="greenhouse",
               posted_at=posted, source=source, company_key=company_key)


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


# ------------------------------------------------------------- broad titles and the funnel

def test_broad_titles_keep_software_work_that_is_not_worded_like_a_target_role():
    prefs = Preferences(targetRoles=["Software Engineer"], locations=["New York, NY"])
    assert is_candidate(job(title="Member of Technical Staff"), prefs)
    assert is_candidate(job(title="Developer, Platform"), prefs)
    assert is_candidate(job(title="Forward Deployed Engineer"), prefs)
    assert not is_candidate(job(title="Mechanical Engineer"), prefs)
    assert not is_candidate(job(title="Sales Engineer"), prefs)
    assert not is_candidate(job(title="Product Designer"), prefs)
    strict = Preferences(targetRoles=["Software Engineer"], locations=["New York, NY"], broadTitles=False)
    assert not is_candidate(job(title="Member of Technical Staff"), strict)


def test_reject_reason_names_the_first_filter_that_drops_a_role():
    prefs = Preferences(targetRoles=["Software Engineer"], locations=["New York, NY"], avoidTitleWords=["senior"],
                        broadTitles=False)
    assert reject_reason(job(), prefs) is None
    assert reject_reason(job(location="Dublin"), prefs) == "location"
    assert reject_reason(job(title="Designer"), prefs) == "title"
    assert reject_reason(job(title="Senior Software Engineer"), prefs) == "avoid"
    assert reject_reason(job(location="Dublin", title="Designer"), prefs) == "location"  # location is checked first
    aged = Preferences(targetRoles=["Software Engineer"], locations=["New York, NY"], maxPostingAgeDays=7, avoidTitleWords=["senior"])
    old = Job(key="k", company="A", title="Designer", url="https://x.test", ats="greenhouse", location="New York, NY", posted_at="2020-01-01T00:00:00Z")
    assert reject_reason(old, aged) == "title"     # age is checked last, so it only counts roles that otherwise fit
    old.title = "Software Engineer"
    assert reject_reason(old, aged) == "age"


# ------------------------------------------------------------ age is a cutoff only for roles that are not early-career

def test_early_career_titles_are_never_too_old_but_other_roles_are():
    from datetime import datetime, timedelta, timezone

    from jobs import ats

    now = datetime(2026, 12, 21, tzinfo=timezone.utc)
    prefs = Preferences(maxPostingAgeDays=365)

    def old(title, days):
        return ats.Job(key=title, company="A", title=title, url="https://b.example/1", ats="greenhouse",
                       posted_at=(now - timedelta(days=days)).isoformat())

    assert filtering.fresh_enough(old("Backend Engineer", 364), prefs, now)
    assert not filtering.fresh_enough(old("Backend Engineer", 400), prefs, now)
    assert filtering.fresh_enough(old("Forward Deployed Software Engineer, New Grad", 556), prefs, now)
    assert filtering.fresh_enough(old("Software Engineer, Early Career", 900), prefs, now)


# ------------------------------------------------------------ title coverage

def test_member_of_technical_staff_is_not_a_senior_title():
    avoid = ["senior", "staff", "principal"]
    for title in ("Member of Technical Staff, Platform", "Member of Technical Staff - Systems", "Members of Technical Staff (Research)", "Technical Staff, Inference"):
        assert not filtering.has_avoided_word(title, avoid), title
        assert filtering.engineering_title(title), title
    for title in ("Staff Software Engineer", "Staff+ Software Engineer, Backend", "Senior Member of Technical Staff", "Staff Engineer, ML Platform"):
        assert filtering.has_avoided_word(title, avoid), title


def test_roles_that_are_not_software_work_are_left_out_of_the_broad_title_match():
    for title in ("Executive Assistant, Engineering & Product", "Customer Engineer", "Solutions Engineer, Enterprise", "Developer Advocate",
                  "Technical Writer, Engineering", "Developer Relations Engineer"):
        assert not filtering.engineering_title(title), title
    for title in ("Software Engineer, Customer Platform", "SDET", "Member of Technical Staff", "Applied AI Engineer", "Forward Deployed Engineer"):
        assert filtering.engineering_title(title) or filtering.title_matches(title, ["Software Engineer"]), title


def test_ny_alone_in_a_list_of_offices_means_new_york_city():
    prefs = Preferences(locations=["New York, NY"], remotePreference="onsite")

    def place(text):
        from jobs import ats

        return filtering.location_ok(ats.Job(key=text, company="A", title="Engineer", url="https://b.example/1", ats="greenhouse", location=text), prefs)

    for text in ("SEA, SF, NY, Toronto", "US-SF, US-NY, US-Remote", "NY", "SF, NY", "New York, NY"):
        assert place(text), text
    for text in ("Buffalo, NY", "Buffalo, NY; Rochester, NY", "Remote - NY", "Albany, NY", "Austin, TX"):
        assert not place(text), text
