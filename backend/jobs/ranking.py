"""Free, weighted ranking of candidate postings, run before any model call.

Every signal adds points (see `Weights` in the preferences). The postings with the most points are
scored by the model first, so the limited budget goes to the likeliest fits. Nothing here rejects a
posting except `avoid_hit`; it only orders them.

Greenhouse lists carry no description, so ranking has two steps: `base_points` from the title, age and
source (available for every posting), then `full_points` once the description has been read.
"""
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.models import Preferences

from . import alerts, filtering
from .ats import Job


@dataclass
class Points:
    total: int = 0
    notes: list[str] = field(default_factory=list)

    def add(self, points: int, note: str) -> None:
        if points:
            self.total += points
            self.notes.append(f"{note} {points:+d}")


def phrase_in(text: str, phrase: str) -> bool:
    """Whole-word, case-insensitive match. Spaces in the phrase match any whitespace; 'c++' and 'node.js' work."""
    words = [re.escape(w) for w in phrase.strip().split()]
    if not words:
        return False
    return re.search(r"(?<![A-Za-z0-9])" + r"\s+".join(words) + r"(?![A-Za-z0-9])", text or "", re.I) is not None


def _title_boost(title: str, prefs: Preferences) -> tuple[int, str]:
    return filtering.title_boost(title, prefs)


def base_points(job: Job, prefs: Preferences, now: datetime | None = None) -> Points:
    w = prefs.weights
    result = Points()
    boost, words = _title_boost(job.title, prefs)
    result.add(boost, f'"{words}" in title')

    for index, role in enumerate(prefs.targetRoles):
        if filtering.title_matches(job.title, [role]):
            result.add(max(w.targetRole - 3 * index, 0), f'matches target role "{role}"')
            break

    age = filtering.age_days(job, now)
    if age is not None and age <= 2:
        result.add(w.posted2Days, "posted in the last 2 days")
    elif age is not None and age <= 4:
        result.add(w.posted4Days, "posted in the last 4 days")
    elif age is not None and age > 60 and boost <= 0 and job.level != "open":
        # Old postings are often kept open for months, so this only nudges them down. Programs for new graduates, and
        # roles whose description welcomes them, are rolling and are not marked down.
        if age > 120:
            result.add(-w.older120Days, "posted over 120 days ago")
        else:
            result.add(-w.older60Days, "posted over 60 days ago")

    if job.source == "watchlist":
        result.add(w.watchlist, "on your watchlist")

    # From the description (see jobs/level.py): roles that welcome new graduates up, roles that ask for years down.
    note = f': "{job.level_note}"' if job.level_note else ""
    if job.level == "open":
        result.add(w.levelOpen, f"open to new grads{note}")
    elif job.level == "closed":
        result.add(-w.levelClosed, f"asks for more experience{note}")
    return result


def full_points(job: Job, prefs: Preferences, now: datetime | None = None) -> Points:
    """Base points plus skills found in the title and description."""
    result = base_points(job, prefs, now)
    w = prefs.weights
    text = f"{job.title}\n{job.description}"
    must = [t for t in prefs.mustHave if phrase_in(text, t)]
    nice = [t for t in prefs.niceToHave if phrase_in(text, t)]
    if must:
        result.add(min(len(must) * w.mustHaveEach, w.mustHaveMax), f"must-have: {', '.join(must[:4])}")
    if nice:
        result.add(min(len(nice) * w.niceToHaveEach, w.niceToHaveMax), f"nice-to-have: {', '.join(nice[:4])}")
    return result


def avoid_hit(job: Job, prefs: Preferences) -> str | None:
    """The first avoid-keyword found in the title or description, or None."""
    text = f"{job.title}\n{job.description}"
    return next((k for k in prefs.avoidKeywords if phrase_in(text, k)), None)


def company_of(job: Job) -> str:
    """Who a role is from, for counting roles per company. The cleaned-up company name, so "Acme Inc" from an alert
    and "Acme" from its board count as one company; the board key is the fallback."""
    return alerts.norm_company(job.company) or job.company_key or job.key


def spread(ranked: list[tuple[Job, Points]], limit: int, per_company: int) -> list[tuple[Job, Points]]:
    """The best `limit` postings, taking at most `per_company` from any one company, so one giant board
    cannot use the whole budget and a scan covers many companies. Input must already be sorted best first."""
    taken: list[tuple[Job, Points]] = []
    counts: dict[str, int] = {}
    if limit <= 0:
        return taken
    for job, points in ranked:
        key = company_of(job)
        if counts.get(key, 0) >= per_company:
            continue
        counts[key] = counts.get(key, 0) + 1
        taken.append((job, points))
        if len(taken) >= limit:
            break
    return taken


GROUPS = ("boards", "alerts", "adzuna", "web")


def group_of(job: Job) -> str:
    """Where a role came from, for sharing the scoring slots. Roles from company boards (Greenhouse, Lever, Ashby, Workable,
    SmartRecruiters) come with a full description; job-alert and Adzuna roles carry a title, place and little else; web
    pages are single postings found by search."""
    return job.ats if job.ats in ("alert", "adzuna", "web") and job.ats != "alert" else {"alert": "alerts"}.get(job.ats, "boards")


def is_external(job: Job) -> bool:
    return group_of(job) != "boards"


def quota_slots(limit: int, board_share: int, alert_share: int) -> dict[str, int]:
    """How many of `limit` slots each group gets. Boards and alerts get their percent; what is left is split evenly between
    Adzuna and web search. Whole slots go by largest remainder, ties to the earlier group."""
    board_share = min(max(board_share, 0), 100)
    alert_share = min(max(alert_share, 0), 100 - board_share)
    other = 100 - board_share - alert_share
    weights = {"boards": board_share, "alerts": alert_share, "adzuna": other / 2, "web": other / 2}
    slots = {g: int(limit * weights[g] // 100) for g in GROUPS}
    left = limit - sum(slots.values())
    by_remainder = sorted(GROUPS, key=lambda g: (-(limit * weights[g] % 100), GROUPS.index(g)))
    for g in by_remainder[:left]:
        slots[g] += 1
    return slots


def split_quota(ranked: list[tuple[Job, Points]], limit: int, per_company: int, board_share: int, alert_share: int = 0
                ) -> list[tuple[Job, Points]]:
    """The best `limit` roles, with a share of the slots held for each source: `board_share` percent for company boards,
    `alert_share` percent for job alerts, and the rest split evenly between Adzuna and web search, so no one source can fill
    a scan. A source that cannot fill its slots hands them to the others, biggest share first. The result keeps the order of
    `ranked`. Input must already be sorted best first."""
    groups = {g: [item for item in ranked if group_of(item[0]) == g] for g in GROUPS}
    slots = quota_slots(limit, board_share, alert_share)
    taken = {g: spread(groups[g], slots[g], per_company) for g in GROUPS}
    spare = sum(slots[g] - len(taken[g]) for g in GROUPS)
    order = sorted(GROUPS, key=lambda g: (-slots[g], GROUPS.index(g)))
    # Unused slots go one at a time to the sources that have a share, biggest first; only when none of them has a role
    # left do sources with no share at all get a turn.
    for eligible in ([g for g in order if slots[g] > 0], order):
        while spare > 0:
            moved = False
            for g in eligible:
                if spare == 0:
                    break
                more = spread(groups[g], len(taken[g]) + 1, per_company)
                if len(more) > len(taken[g]):
                    taken[g], spare, moved = more, spare - 1, True
            if not moved:
                break
    chosen = {id(item[0]) for items in taken.values() for item in items}
    return [item for item in ranked if id(item[0]) in chosen]


def by_points(items: list[tuple[Job, Points]], now: datetime | None = None) -> list[tuple[Job, Points]]:
    """Most points first; newer first among equals."""
    floor = datetime.min.replace(tzinfo=timezone.utc)
    return sorted(items, key=lambda it: (it[1].total, filtering.parse_date(it[0].posted_at) or floor), reverse=True)
