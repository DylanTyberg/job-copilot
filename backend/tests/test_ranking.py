from datetime import datetime, timedelta, timezone

import pytest

from app.models import BoostWord, Fact, Preferences, Weights
from jobs import ranking
from jobs.ats import Job
from jobs.ranking import Points, avoid_hit, base_points, by_points, full_points, phrase_in, spread
from jobs.retrieval import select_facts

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def job(title="Software Engineer", description="", posted="", source="discovered", company_key="gh:a", key=None, company="Acme"):
    return Job(key=key or title, company=company, title=title, url="https://x.test", ats="greenhouse",
               description=description, posted_at=posted, source=source, company_key=company_key)


def pts(j, prefs=None, full=True):
    prefs = prefs or Preferences()
    return (full_points if full else base_points)(j, prefs, NOW)


# -------------------------------------------------------------- phrase matching

@pytest.mark.parametrize("text,phrase,expected", [
    ("We use Node.js and C++ daily", "node.js", True),
    ("We use Node.js and C++ daily", "c++", True),
    ("Java and JavaScript", "java", True),
    ("JavaScript only", "java", False),                 # whole words only
    ("security   clearance required", "security clearance", True),
    ("Experience with REACT", "react", True),
    ("reactive systems", "react", False),
    ("", "react", False),
    ("anything", "  ", False),
])
def test_phrase_in(text, phrase, expected):
    assert phrase_in(text, phrase) is expected


# ----------------------------------------------------------------- title boosts

def test_a_junior_title_outweighs_several_matching_skills():
    """The example that motivated this: Junior in the title counts for more than skill matches."""
    prefs = Preferences(mustHave=["typescript", "react", "aws", "python"], niceToHave=["docker"])
    junior = pts(job("Junior Software Engineer", "We use docker."), prefs)
    skills = pts(job("Software Engineer", "TypeScript, React, AWS and Python, plus docker."), prefs)
    assert junior.total > skills.total
    assert any('"junior" in title +30' in n for n in junior.notes)


def test_only_the_biggest_title_boost_counts_but_penalties_all_apply():
    prefs = Preferences(weights=Weights(titleBoosts=[
        BoostWord(word="junior", points=30), BoostWord(word="entry level", points=20),
        BoostWord(word="contract", points=-25), BoostWord(word="remote", points=-5)]))
    assert pts(job("Junior Entry Level Engineer"), prefs, full=False).total == 30
    assert pts(job("Junior Engineer (Contract, Remote)"), prefs, full=False).total == 30 - 25 - 5
    assert pts(job("Engineer"), prefs, full=False).total == 0


def test_boosts_can_be_changed_or_emptied():
    prefs = Preferences(weights=Weights(titleBoosts=[]))
    assert pts(job("Junior Engineer"), prefs, full=False).total == 0
    prefs = Preferences(weights=Weights(titleBoosts=[BoostWord(word="platform", points=40)]))
    assert pts(job("Platform Engineer"), prefs, full=False).total == 40


def test_target_roles_score_by_position():
    prefs = Preferences(targetRoles=["Software Engineer", "Cloud Engineer", "AI Engineer"])
    assert pts(job("Software Engineer"), prefs, full=False).total == 15
    assert pts(job("Cloud Engineer"), prefs, full=False).total == 12
    assert pts(job("AI Engineer"), prefs, full=False).total == 9
    assert pts(job("Designer"), prefs, full=False).total == 0


# ------------------------------------------------------------- age and source

def test_recent_postings_and_watchlist_earn_points():
    assert pts(job(posted="2026-12-17T12:00:00Z"), full=False).total == 10
    assert pts(job(posted="2026-12-15T12:00:00Z"), full=False).total == 5
    assert pts(job(posted="2026-12-01T00:00:00Z"), full=False).total == 0
    assert pts(job(posted=""), full=False).total == 0
    assert pts(job(source="watchlist"), full=False).total == 5


# ------------------------------------------------------------------- skills

def test_skills_add_points_with_caps_and_name_the_hits():
    prefs = Preferences(mustHave=["python", "aws", "sql", "react", "typescript"], niceToHave=["docker", "kubernetes"])
    got = pts(job("Engineer", "Python, AWS, SQL, React, TypeScript, Docker, Kubernetes"), prefs)
    assert got.total == 24 + 4   # 5 must-haves would be 30 but cap at 24; 2 nice-to-haves at 2 each
    assert any(n.startswith("must-have: python, aws, sql, react") for n in got.notes)
    assert pts(job("Engineer", "Python only"), prefs).total == 6


def test_skill_points_need_the_description_so_base_points_ignore_them():
    prefs = Preferences(mustHave=["python"])
    assert pts(job("Engineer", "python"), prefs, full=False).total == 0
    assert pts(job("Engineer", "python"), prefs, full=True).total == 6


def test_weights_are_adjustable():
    prefs = Preferences(mustHave=["python"], weights=Weights(mustHaveEach=50, mustHaveMax=50))
    assert pts(job("Engineer", "python"), prefs).total == 50


# ------------------------------------------------------------- avoid keywords

def test_avoid_keywords_find_phrases_in_title_or_description():
    prefs = Preferences(avoidKeywords=["security clearance", "c++"])
    assert avoid_hit(job("Engineer", "Active Security Clearance required"), prefs) == "security clearance"
    assert avoid_hit(job("C++ Engineer", ""), prefs) == "c++"
    assert avoid_hit(job("Engineer", "We value clearance of tech debt"), prefs) is None
    assert avoid_hit(job("Engineer", "anything"), Preferences()) is None


# --------------------------------------------------------- ordering and spread

def test_by_points_orders_best_first_and_newer_wins_ties():
    a = (job("a", posted="2026-12-10T00:00:00Z", key="a"), Points(10))
    b = (job("b", posted="2026-12-17T00:00:00Z", key="b"), Points(10))
    c = (job("c", key="c"), Points(40))
    d = (job("d", key="d"), Points(10))   # undated sorts last among equals
    assert [j.key for j, _ in by_points([a, d, b, c], NOW)] == ["c", "b", "a", "d"]


def test_spread_limits_each_company_and_the_total():
    items = [(job(f"a{i}", company_key="gh:a", key=f"a{i}", company="Alpha"), Points(100 - i)) for i in range(8)]
    items += [(job(f"b{i}", company_key="gh:b", key=f"b{i}", company="Beta"), Points(10 - i)) for i in range(3)]
    keys = [j.key for j, _ in spread(items, limit=7, per_company=3)]
    assert keys == ["a0", "a1", "a2", "b0", "b1", "b2"]    # a is capped at 3, so b gets a share
    assert len(spread(items, limit=2, per_company=3)) == 2


# ---------------------------------------------------------------- retrieval

def fact(i, title, tags=(), org="", type_="skill", text="x", updated="2026-01-01"):
    return Fact(factId=f"f{i}", type=type_, title=title, text=text, tags=list(tags), org=org,
                createdAt=updated, updatedAt=updated)


BANK = [
    fact(1, "Serverless apps", ["aws", "lambda", "serverless"], type_="project"),
    fact(2, "Frontend", ["react", "typescript"]),
    fact(3, "Security work", ["owasp", "pentest"], type_="achievement"),
    fact(4, "Django analytics", ["django", "python"], org="Initech", type_="project"),
    fact(5, "B.S. Computer Science", ["education"], type_="education"),
    fact(6, "Capstone", ["agile"], type_="project"),
    fact(7, "Docker and CI", ["docker", "ci/cd"]),
    fact(8, "Kubernetes ops", ["kubernetes"], type_="experience"),
]


def test_retrieval_puts_matching_facts_first():
    picked = select_facts("Backend Engineer", "Python and Django on AWS Lambda, OWASP aware", BANK, k=3, minimum=1)
    assert [f.factId for f in picked][:3] == ["f4", "f1", "f3"] or {f.factId for f in picked} == {"f4", "f1", "f3"}
    assert len(picked) == 3


def test_retrieval_pads_with_general_facts_when_little_matches():
    picked = select_facts("Chef", "Cook things in a kitchen", BANK, k=12, minimum=4)
    assert len(picked) == 4
    assert picked[0].factId == "f8"                       # experience sorts before projects and skills
    assert {f.type for f in picked[:2]} <= {"experience", "project"}


def test_retrieval_never_returns_more_than_the_bank_or_k():
    assert len(select_facts("x", "react aws django docker kubernetes owasp", BANK, k=2, minimum=6)) == 6
    assert len(select_facts("x", "", BANK[:2], k=12, minimum=6)) == 2
    assert select_facts("x", "react", [], k=12, minimum=6) == []


def test_title_words_and_organizations_count_a_little():
    picked = select_facts("Engineer", "We use the Initech platform for analytics", BANK, k=1, minimum=1)
    assert picked[0].factId == "f4"


# ------------------------------------------------------- slots for boards and external roles

def _ranked(n_boards, n_external, *, boards_first=False):
    """Alternating best-first list unless boards_first. Points fall by one per item, so list order is rank order."""
    items = []
    boards = [Job(key=f"b{i}", company=f"Board{i}", title="Software Engineer", url="https://x.test", ats="greenhouse") for i in range(n_boards)]
    external = [Job(key=f"x{i}", company=f"Ext{i}", title="Software Engineer", url="https://x.test", ats="adzuna" if i % 2 else "alert") for i in range(n_external)]
    if boards_first:
        order = boards + external
    else:
        order = [j for pair in zip(external, boards) for j in pair] + external[len(boards):] + boards[len(external):]
    for rank, job in enumerate(order):
        items.append((job, ranking.Points(total=100 - rank)))
    return items


def _keys(items):
    return [job.key for job, _ in items]


def test_boards_get_their_share_even_when_external_roles_rank_higher():
    ranked = _ranked(20, 20)        # external roles outrank the board role next to them every time
    picked = ranking.split_quota(ranked, 10, 5, 60, 40)
    assert len([k for k in _keys(picked) if k.startswith("b")]) == 6 and len([k for k in _keys(picked) if k.startswith("x")]) == 4
    # only the best alert roles make it (the x roles alternate alert, adzuna), in rank order
    assert [k for k in _keys(picked) if k.startswith("x")] == ["x0", "x2", "x4", "x6"]
    assert _keys(picked) == sorted(_keys(picked), key=lambda k: _keys(ranked).index(k))


def test_unused_slots_go_to_the_other_group():
    few_boards = ranking.split_quota(_ranked(2, 20), 10, 5, 60, 40)
    assert sum(k.startswith("b") for k in _keys(few_boards)) == 2 and len(few_boards) == 10
    few_external = ranking.split_quota(_ranked(20, 1), 10, 5, 60, 40)
    assert sum(k.startswith("x") for k in _keys(few_external)) == 1 and len(few_external) == 10
    assert ranking.split_quota([], 10, 5, 60) == []


def test_the_extremes_and_rounding():
    assert all(k.startswith("b") for k in _keys(ranking.split_quota(_ranked(20, 20), 10, 5, 100)))
    assert all(k.startswith("x") for k in _keys(ranking.split_quota(_ranked(20, 20), 10, 5, 0, 100)))
    odd = ranking.split_quota(_ranked(20, 20), 5, 5, 50, 50)
    assert sum(k.startswith("b") for k in _keys(odd)) == 3  # the odd slot goes to boards


def _by_source(**counts):
    """Best-first list with the sources interleaved: n roles per source, named a0.. (alerts), z0.. (adzuna), w0.. (web), b0.. (boards)."""
    kinds = {"b": "greenhouse", "a": "alert", "z": "adzuna", "w": "web"}
    per = {prefix: [Job(key=f"{prefix}{i}", company=f"{prefix}Co{i}", title="Software Engineer", url="https://x.test", ats=kinds[prefix])
                    for i in range(n)] for prefix, n in counts.items()}
    shortest = min(len(v) for v in per.values())
    order = [job for i in range(shortest) for v in per.values() for job in [v[i]]]
    order += [job for v in per.values() for job in v[shortest:]]
    return [(job, ranking.Points(total=1000 - rank)) for rank, job in enumerate(order)]


def _count(picked, prefix):
    return sum(k.startswith(prefix) for k in _keys(picked))


def test_slots_are_shared_half_boards_quarter_alerts_quarter_adzuna_and_web():
    slots = ranking.quota_slots(40, 50, 25)
    assert slots == {"boards": 20, "alerts": 10, "adzuna": 5, "web": 5}
    assert sum(ranking.quota_slots(30, 50, 25).values()) == 30
    assert sum(ranking.quota_slots(7, 33, 33).values()) == 7
    assert ranking.quota_slots(10, 100, 0) == {"boards": 10, "alerts": 0, "adzuna": 0, "web": 0}
    assert ranking.quota_slots(10, 80, 80)["alerts"] == 2  # the alert share is cut back so the two never pass 100


def test_web_search_cannot_crowd_out_the_other_sources():
    ranked = _by_source(w=40, b=40, a=40, z=40)
    ranked = [(job, ranking.Points(total=(2000 if job.key.startswith("w") else 0) - i)) for i, (job, _) in enumerate(ranked)]
    ranked.sort(key=lambda it: -it[1].total)  # every web role outranks all the others
    picked = ranking.split_quota(ranked, 40, 5, 50, 25)
    assert _count(picked, "w") == 5 and _count(picked, "b") == 20 and _count(picked, "a") == 10 and _count(picked, "z") == 5


def test_a_short_source_hands_its_slots_to_the_others():
    ranked = _by_source(b=30, a=2, z=30, w=0)
    picked = ranking.split_quota(ranked, 20, 5, 50, 25)
    assert len(picked) == 20 and _count(picked, "a") == 2
    assert _count(picked, "b") >= 10 and _count(picked, "z") >= 5
    nothing_else = ranking.split_quota(_by_source(a=30, b=1), 20, 5, 50, 25)
    assert len(nothing_else) == 20 and _count(nothing_else, "b") == 1


def test_group_of_names_every_source():
    mk = lambda ats: Job(key="k", company="C", title="T", url="https://x.test", ats=ats)
    assert [ranking.group_of(mk(a)) for a in ("greenhouse", "lever", "ashby", "workable", "smartrecruiters", "alert", "adzuna", "web")] == \
        ["boards", "boards", "boards", "boards", "boards", "alerts", "adzuna", "web"]


def test_the_per_company_cap_still_applies_inside_each_group():
    same = [(Job(key=f"b{i}", company="Same", title="Engineer", url="https://x.test", ats="greenhouse", company_key="greenhouse:same"),
             ranking.Points(total=50 - i)) for i in range(8)]
    other = _ranked(0, 6)
    picked = ranking.split_quota(sorted(same + other, key=lambda it: -it[1].total), 10, 2, 60)
    assert sum(k.startswith("b") for k in _keys(picked)) == 2


def test_one_company_is_one_company_across_sources():
    from jobs.ats import Job
    board = Job(key="greenhouse:acme:1", company="Acme", title="Software Engineer", url="https://x.example/1", ats="greenhouse", company_key="greenhouse:acme")
    alert = Job(key="alert:2", company="Acme, Inc.", title="Software Engineer II", url="https://x.example/2", ats="alert")
    other = Job(key="alert:3", company="Globex", title="Software Engineer", url="https://x.example/3", ats="alert")
    assert ranking.company_of(board) == ranking.company_of(alert) != ranking.company_of(other)
    ranked = [(board, Points(total=50)), (alert, Points(total=40)), (other, Points(total=30))]
    assert [j.key for j, _ in spread(ranked, limit=3, per_company=1)] == ["greenhouse:acme:1", "alert:3"]


def test_the_default_is_one_scored_role_per_company():
    from app.models import Preferences
    assert Preferences().perCompany == 1


# ------------------------------------------------------------ old postings are nudged down, not dropped

def _aged(title, days, level=""):
    now = datetime(2026, 12, 21, tzinfo=timezone.utc)
    job = Job(key=f"greenhouse:acme:{title}:{days}", company="Acme", title=title, url="https://b.example/1", ats="greenhouse",
                  posted_at=(now - timedelta(days=days)).isoformat(), level=level)
    return job, now


def test_old_postings_lose_points_in_two_steps():
    prefs = Preferences()
    totals = {}
    for days in (30, 61, 121):
        job, now = _aged("Backend Engineer", days)
        totals[days] = ranking.base_points(job, prefs, now)
    assert totals[61].total == totals[30].total - 10 and totals[121].total == totals[30].total - 20
    assert "posted over 120 days ago -20" in totals[121].notes and "posted over 60 days ago -10" in totals[61].notes


def test_early_career_titles_and_open_roles_are_not_marked_down_for_age():
    prefs = Preferences()
    job, now = _aged("Software Engineer, New Grad", 300)
    assert not any("days ago" in n for n in ranking.base_points(job, prefs, now).notes)
    job, now = _aged("Backend Engineer", 300, level="open")
    assert not any("over" in n for n in ranking.base_points(job, prefs, now).notes)
    job, now = _aged("Backend Engineer", 300, level="closed")
    assert "posted over 120 days ago -20" in ranking.base_points(job, prefs, now).notes
