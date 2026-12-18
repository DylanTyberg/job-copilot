"""Cheap, deterministic filters that run before any model call.

They decide what is worth paying to score. Anything subtle (seniority fit, deal breakers) is left
to the model; these only remove the obvious misses.
"""
import re
from datetime import datetime, timezone

from app.models import Preferences

from .ats import Job

_ALIASES = {"nyc": "new york", "sf": "san francisco", "bay area": "san francisco", "la": "los angeles"}


def _norm(text: str) -> str:
    text = (text or "").lower()
    text = re.sub(r"full[\s-]*stack", "full stack", text)
    text = re.sub(r"\bdevelopers?\b", "engineer", text)
    text = re.sub(r"\bengineers\b", "engineer", text)
    return " ".join(re.findall(r"[a-z0-9+#]+", text))


def title_matches(title: str, roles: list[str]) -> bool:
    """True if the title contains every word of at least one target role. No roles means no filter."""
    if not roles:
        return True
    words = set(_norm(title).split())
    return any(set(_norm(role).split()) <= words for role in roles)


def has_avoided_word(title: str, avoid: list[str]) -> bool:
    padded = f" {_norm(title)} "
    return any(f" {_norm(word)} " in padded for word in avoid if _norm(word))


def location_ok(job: Job, prefs: Preferences) -> bool:
    if prefs.remotePreference == "remote" and job.workplace in ("hybrid", "onsite"):
        return False
    if job.workplace == "remote" or "remote" in job.location.lower() or not job.location.strip():
        return True
    if not prefs.locations:
        return True
    where = " ".join(re.findall(r"[a-z0-9]+", job.location.lower()))
    for place in prefs.locations:
        city = place.split(",")[0].lower().strip()
        if city.startswith("remote"):
            continue
        for name in {city, _ALIASES.get(city, city)}:
            if name and " ".join(re.findall(r"[a-z0-9]+", name)) in where:
                return True
    return False


def parse_date(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def age_days(job: Job, now: datetime | None = None) -> float | None:
    """Days since posting, or None when the posting has no usable date."""
    posted = parse_date(job.posted_at)
    if posted is None:
        return None
    return ((now or datetime.now(timezone.utc)) - posted).total_seconds() / 86400


def fresh_enough(job: Job, prefs: Preferences, now: datetime | None = None) -> bool:
    """Undated postings (web finds) are kept; the model can judge them from the page."""
    if prefs.maxPostingAgeDays is None:
        return True
    age = age_days(job, now)
    return age is None or age <= prefs.maxPostingAgeDays


def is_candidate(job: Job, prefs: Preferences, now: datetime | None = None) -> bool:
    return (
        title_matches(job.title, prefs.targetRoles)
        and not has_avoided_word(job.title, prefs.avoidTitleWords)
        and location_ok(job, prefs)
        and fresh_enough(job, prefs, now)
    )


# ----------------------------------------------------------- years required

_YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:(?:-|\u2013|to)\s*\d{1,2}\s*\+?\s*)?(?:years?|yrs?)\b", re.I)


def required_years(text: str) -> int:
    """The largest 'N years' requirement in the text, counting only mentions near experience wording.

    '3-5 years of experience' counts as 3. Company-history lines like 'for 20 years we have...' are ignored.
    """
    found = [0]
    for match in _YEARS.finditer(text or ""):
        window = text[max(0, match.start() - 60) : match.end() + 60].lower()
        if any(word in window for word in ("experience", "required", "minimum", "at least", "qualif")):
            found.append(int(match.group(1)))
    return max(found)


# ------------------------------------------------------------- prioritising

_EARLY_CAREER = ("new grad", "new graduate", "entry level", "junior", "associate", "early career", "graduate",
                 "university", "engineer i", "engineer 1", "developer i", "swe i")


def early_career_title(title: str) -> bool:
    padded = f" {_norm(title)} "
    return any(f" {phrase} " in padded for phrase in _EARLY_CAREER)


def recency_bucket(job: Job, now: datetime | None = None) -> int:
    """0: posted in the last 2 days, 1: last 4 days or undated, 2: older."""
    age = age_days(job, now)
    if age is None:
        return 1
    return 0 if age <= 2 else 1 if age <= 4 else 2


def prioritize(
    jobs: list[Job], prefs: Preferences, watchlist_share: int = 3, other_share: int = 2, now: datetime | None = None
) -> list[Job]:
    """Order for scoring when there are more candidates than the cap allows.

    Newest first: postings from the last 2 days all go before older ones. Inside each age band,
    entry-level titles come first (only if you limit years of experience), and companies take turns
    so one giant board cannot use the whole budget. Your watchlist and discovered/web finds are
    mixed 3:2, so discovery gets a guaranteed share.
    """
    early = prefs.maxYearsExperience is not None and prefs.maxYearsExperience <= 3
    floor = datetime.min.replace(tzinfo=timezone.utc)
    ordered = sorted(jobs, key=lambda j: parse_date(j.posted_at) or floor, reverse=True)
    if early:
        ordered.sort(key=lambda j: not early_career_title(j.title))

    def round_robin(group: list[Job]) -> list[Job]:
        by_company: dict[str, list[Job]] = {}
        for job in group:
            by_company.setdefault(job.company_key or job.key, []).append(job)
        result: list[Job] = []
        queues = list(by_company.values())
        while queues:
            result += [q.pop(0) for q in queues]
            queues = [q for q in queues if q]
        return result

    def ranked(group: list[Job]) -> list[Job]:
        result: list[Job] = []
        for bucket in (0, 1, 2):
            result += round_robin([j for j in group if recency_bucket(j, now) == bucket])
        return result

    mine = ranked([j for j in ordered if j.source == "watchlist"])
    others = ranked([j for j in ordered if j.source != "watchlist"])
    mixed: list[Job] = []
    while mine or others:
        mixed += mine[:watchlist_share] + others[:other_share]
        mine, others = mine[watchlist_share:], others[other_share:]
    return mixed
