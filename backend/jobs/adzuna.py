"""Adzuna job search: a free API that gathers listings from many employers and job sites.

It is used to find roles on boards the scout does not read. Each result has a title, company, place, date, pay and a
short excerpt of the description (not the whole text), so roles from here are scored from that much. Results are
filtered and matched against boards you already scan by the same code that handles job-alert emails.

Keys come from the job-copilot/keys secret (adzunaAppId, adzunaAppKey), typed in the AWS console by you. The keys travel
in the request URL, so errors here never include the URL.
"""
import re
from urllib.parse import urlencode

from app.models import Preferences

from . import ats
from .ats import Job, Getter, _http_url, html_to_text

ENDPOINT = "https://api.adzuna.com/v1/api/jobs/us/search/1"
RESULTS_PER_PAGE = 50
DEFAULT_MAX_DAYS = 30
MAX_DAYS_CAP = 90


def places(prefs: Preferences) -> list[str]:
    """City names to search. Remote entries are skipped: Adzuna can't filter for remote work."""
    out: list[str] = []
    for place in prefs.locations[:6]:
        city = re.sub(r"\(.*?\)", "", place.split(",")[0]).strip()
        if city and not city.lower().startswith("remote") and city not in out:
            out.append(city)
    return out


def queries(prefs: Preferences) -> list[tuple[str, str]]:
    """Every (role, place) pair, in a stable order so a rotating cursor covers all of them over time."""
    roles = [re.sub(r"\s+", " ", re.sub(r"[()]", " ", r)).strip() for r in prefs.targetRoles[:10]] or ["Software Engineer"]
    return [(role, place) for place in places(prefs) for role in roles if role]


def pick(all_queries: list, cursor: int, count: int) -> tuple[list, int]:
    if not all_queries or count <= 0:
        return [], cursor
    start = cursor % len(all_queries)
    chosen = [all_queries[(start + i) % len(all_queries)] for i in range(min(count, len(all_queries)))]
    return chosen, (start + len(chosen)) % len(all_queries)


def build_url(app_id: str, app_key: str, role: str, place: str, max_days: int) -> str:
    params = {
        "app_id": app_id, "app_key": app_key, "results_per_page": RESULTS_PER_PAGE, "title_only": role,
        "where": place, "max_days_old": max_days, "sort_by": "date", "content-type": "application/json",
    }
    return f"{ENDPOINT}?{urlencode(params)}"


def _line(value) -> str:
    """Adzuna wraps matched words in <strong>; strip that and keep one line."""
    return re.sub(r"\s+", " ", html_to_text(str(value or ""))).strip()


def _money(low, high) -> str:
    try:
        low, high = float(low), float(high)
    except (TypeError, ValueError):
        return ""
    if low <= 0 or high <= 0:
        return ""
    fmt = lambda n: f"${n / 1000:.0f}K" if n >= 1000 else f"${n:.0f}"
    return fmt(low) if round(low) == round(high) else f"{fmt(low)}-{fmt(high)}"


def normalize(item: dict) -> Job | None:
    job_id = str(item.get("id") or "")
    url = _http_url(item.get("redirect_url") or "")
    title = _line(item.get("title"))
    company = _line((item.get("company") or {}).get("display_name"))
    if not re.fullmatch(r"[A-Za-z0-9_-]{3,40}", job_id) or not url or not title or not company:
        return None
    location = _line((item.get("location") or {}).get("display_name"))
    predicted = str(item.get("salary_is_predicted") or "0") not in ("0", "", "false", "False")
    return Job(
        key=f"adzuna:{job_id}", company=company, title=title[:160], url=url, ats="adzuna", location=location,
        workplace=ats._workplace(title, location), posted_at=item.get("created") or "",
        salary="" if predicted else _money(item.get("salary_min"), item.get("salary_max")),
        description=_line(item.get("description"))[:1500], source="adzuna",
    )


class AdzunaError(Exception):
    """A search failed. The message is shown to the user and never contains the request URL."""


def search(app_id: str, app_key: str, role: str, place: str, max_days: int, get: Getter = ats.http_get) -> list[Job]:
    try:
        data = get(build_url(app_id, app_key, role, place, max_days))
    except ats.BoardError as error:
        text = str(error)
        if "401" in text or "403" in text:
            raise AdzunaError("Adzuna rejected the keys. Check adzunaAppId and adzunaAppKey in the job-copilot/keys secret.") from None
        if "429" in text:
            raise AdzunaError("Adzuna says the call limit is reached.") from None
        raise AdzunaError(f"Adzuna search failed ({text[:80]})") from None
    return [job for item in (data or {}).get("results", []) if (job := normalize(item))]


def run(app_id: str, app_key: str, prefs: Preferences, cursor: int, count: int, get: Getter = ats.http_get
        ) -> tuple[list[Job], int, int, list[str]]:
    """Runs the next `count` searches. Returns (jobs, searches made, new cursor, warnings). Stops at the first hard error."""
    max_days = min(prefs.maxPostingAgeDays or DEFAULT_MAX_DAYS, MAX_DAYS_CAP)
    chosen, next_cursor = pick(queries(prefs), cursor, count)
    found: dict[str, Job] = {}
    made = 0
    warnings: list[str] = []
    for index, (role, place) in enumerate(chosen):
        try:
            results = search(app_id, app_key, role, place, max_days, get)
        except AdzunaError as error:
            warnings.append(str(error))
            if "rejected" in str(error) or "limit" in str(error):
                # nothing after this will work; keep the cursor where this search was so it is retried first
                next_cursor = (cursor + index) % max(len(queries(prefs)), 1)
                break
            made += 1
            continue
        made += 1
        for job in results:
            found.setdefault(job.key, job)
    return list(found.values()), made, next_cursor, warnings
