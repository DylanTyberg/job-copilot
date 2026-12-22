"""Cheap, deterministic filters that run before any model call.

They decide what is worth paying to score. Anything subtle (seniority fit, deal breakers) is left
to the model; these only remove the obvious misses.
"""
import re
from datetime import datetime, timezone

from app.models import Preferences

from .ats import Job

# Other names a place goes by, so "NYC", "Brooklyn" or "SF" count as the city you listed.
_METRO = {
    "new york": ["nyc", "new york city", "manhattan", "brooklyn", "queens", "bronx", "staten island", "long island city"],
    "san francisco": ["sf", "bay area", "south san francisco"],
    "los angeles": ["la", "santa monica"],
}
_ALIASES = {alias: city for city, names in _METRO.items() for alias in names}

# Remote postings that name somewhere other than the US. A plain "Remote" is kept; the model reads the posting.
_ABROAD = re.compile(
    r"\b(canada|toronto|vancouver|uk|united kingdom|london|england|ireland|dublin|germany|berlin|france|paris|spain|"
    r"netherlands|poland|portugal|sweden|europe|emea|eu|apac|asia|india|bangalore|singapore|japan|australia|sydney|"
    r"brazil|mexico|latam|latin america|israel|argentina|colombia|philippines|nigeria|south africa)\b"
)
_US = re.compile(r"\b(us|usa|u s|united states|america|north america)\b")


def _norm(text: str) -> str:
    text = (text or "").lower()
    text = re.sub(r"full[\s-]*stack", "full stack", text)
    text = re.sub(r"\bdevelopers?\b", "engineer", text)
    text = re.sub(r"\bengineers\b", "engineer", text)
    text = re.sub(r"\b([a-z]{4,})\++", r"\1", text)  # "Staff+" is "staff"; "c++" keeps its pluses
    return " ".join(re.findall(r"[a-z0-9+#]+", text))


def title_matches(title: str, roles: list[str]) -> bool:
    """True if the title contains every word of at least one target role. No roles means no filter."""
    if not roles:
        return True
    words = set(_norm(title).split())
    return any(set(_norm(role).split()) <= words for role in roles)


# "Member of Technical Staff" is a title many AI companies give to engineers at any level, not a seniority word.
_TECHNICAL_STAFF = re.compile(r"\b(?:members? of )?technical staff\b")


def has_avoided_word(title: str, avoid: list[str]) -> bool:
    padded = f" {_TECHNICAL_STAFF.sub('mts', _norm(title))} "
    return any(f" {_norm(word)} " in padded for word in avoid if _norm(word))


def _words(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (text or "").lower()))


def _wants_remote(prefs: Preferences) -> bool:
    """Remote roles are wanted when you say remote only, or say any and list a remote place (like "Remote (US)")."""
    if prefs.remotePreference == "remote":
        return True
    return prefs.remotePreference == "any" and any(_words(p).startswith("remote") for p in prefs.locations)


_NEW_YORK_ABBREVIATIONS = ("ny", "us-ny", "us ny")


def lists_ny_abbreviation(location: str) -> bool:
    """True when "NY" stands alone as one of a list of offices ("SF, NY, SEA" or "US-NY"), meaning New York City.

    "Buffalo, NY" and "Remote - NY" mean somewhere in the state, so a city name or a dash before it does not count."""
    for group in re.split(r"[;|/]", location or ""):
        parts = [p.strip() for p in group.split(",")]
        for index, part in enumerate(parts):
            if part.lower() in _NEW_YORK_ABBREVIATIONS and (part.lower() != "ny" or index == 0 or len(parts[index - 1].replace(" ", "")) <= 3):
                return True
    return False


def _in_listed_place(where: str, prefs: Preferences, raw: str = "") -> bool:
    padded = f" {where} "
    for place in prefs.locations:
        city = _words(place.split(",")[0])
        if not city or city.startswith("remote"):
            continue
        home = _ALIASES.get(city, city)
        names = {city, home, *_METRO.get(home, [])}
        if any(name and f" {name} " in padded for name in names):
            return True
        if home == "new york" and lists_ny_abbreviation(raw):
            return True
    return False


def location_ok(job: Job, prefs: Preferences) -> bool:
    """Office roles must be in a place you listed (or a known name for it). Remote roles pass only if you
    want remote, and not when they name a country other than the US. Roles with no location are kept."""
    where = _words(job.location)
    if not where and job.workplace != "remote":
        return True
    if prefs.remotePreference == "remote" and job.workplace in ("hybrid", "onsite"):
        return False
    if not prefs.locations:
        return True
    if _in_listed_place(where, prefs, job.location):
        return True
    if job.workplace == "remote" or "remote" in where or "anywhere" in where:
        if not _wants_remote(prefs):
            return False
        return bool(_US.search(where)) or not _ABROAD.search(where)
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


def title_boost(title: str, prefs: Preferences) -> tuple[int, str]:
    """Points your title boosts give a title, and the words behind them. The biggest gain counts once, so
    'Junior Entry Level' is not double counted; matching penalties (negative points) all apply."""
    padded = f" {_norm(title)} "
    hits = [(b.points, b.word) for b in prefs.weights.titleBoosts if _norm(b.word) and f" {_norm(b.word)} " in padded]
    gains = [h for h in hits if h[0] > 0]
    losses = [h for h in hits if h[0] < 0]
    best = max(gains) if gains else None
    total = (best[0] if best else 0) + sum(p for p, _ in losses)
    names = ([best[1]] if best else []) + [w for _, w in losses]
    return total, ", ".join(names)


def names_early_career(title: str, prefs: Preferences) -> bool:
    """True when the title says junior, new grad, early career and the like (any title your boosts reward)."""
    return title_boost(title, prefs)[0] > 0


def fresh_enough(job: Job, prefs: Preferences, now: datetime | None = None) -> bool:
    """Undated postings (web finds) are kept; the model can judge them from the page.

    Programs for new graduates keep one posting open until the class is filled, so a title that names one is never too old."""
    if prefs.maxPostingAgeDays is None:
        return True
    age = age_days(job, now)
    return age is None or age <= prefs.maxPostingAgeDays or names_early_career(job.title, prefs)


# Titles that are plausibly software work, so a role like "Member of Technical Staff" or "Developer, Platform"
# is not lost just because it is not worded like one of your target roles. The scorer judges the rest.
_ENGINEERING = re.compile(
    r"\b(engineer|engineering|developer|software|swe|sde|programmer|full stack|backend|back end|frontend|front end|"
    r"devops|sre|site reliability|machine learning|ml|mts|member of technical staff|technical staff|forward deployed|technologist|"
    r"sdet)\b"
)
_NOT_SOFTWARE = re.compile(
    r"\b(mechanical|electrical|civil|chemical|manufacturing|hardware|structural|aerospace|optical|rf|field|process|"
    r"facilities|plant|quality|safety|nurse|sales|account|marketing|recruiter|support|assistant|customer|solutions?|advocate|"
    r"relations|evangelist|writer|designer|counsel|legal|finance|accountant|recruiting)\b"
)


def engineering_title(title: str) -> bool:
    text = _norm(title)
    return bool(_ENGINEERING.search(text)) and not _NOT_SOFTWARE.search(text)


def title_ok(title: str, prefs: Preferences) -> bool:
    """A target role matches, or (with broadTitles on) any title that looks like software work."""
    return title_matches(title, prefs.targetRoles) or (prefs.broadTitles and engineering_title(title))


def reject_reason(job: Job, prefs: Preferences, now: datetime | None = None) -> str | None:
    """The first free filter that skips this posting, or None when it is a candidate.

    The order puts location first, then title and skip words, then age. Each count only covers roles that got past the
    earlier filters, so "too old" is the number of otherwise-good roles lost to the age limit.
    """
    if not location_ok(job, prefs):
        return "location"
    if not title_ok(job.title, prefs):
        return "title"
    if has_avoided_word(job.title, prefs.avoidTitleWords):
        return "avoid"
    if not fresh_enough(job, prefs, now):
        return "age"
    return None


def is_candidate(job: Job, prefs: Preferences, now: datetime | None = None) -> bool:
    return reject_reason(job, prefs, now) is None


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
