"""Finds people to write to at a company.

Order of attempts:
  1. Hunter Domain Search, if a key is set and this month's call cap is not used up. It gives business emails.
  2. Public web search for professional profiles (name, job title, link, no email) if Hunter gave nothing.

Everything found is untrusted text from outside. It is checked and clamped here, ranked by plain rules on the
job title (a recruiter first, then an engineering manager, then senior engineering leaders), and shown to you
with where it came from. The model never decides who is contacted.
"""
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app import store

from . import hunter, tavily

log = logging.getLogger(__name__)

MAX_CONTACTS = 4
CACHE_DAYS_FOUND = 30
CACHE_DAYS_EMPTY = 7
HUNTER_DEPARTMENTS = "hr,it,management,executive"
SEARCH_RESULTS = 8

_EMAIL = re.compile(r"^[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,200}\.[A-Za-z]{2,}$")
_PROFILE = re.compile(r"^https://([a-z]{2,3}\.)?linkedin\.com/in/[A-Za-z0-9%_\-]{2,100}/?$")
_NAME = re.compile(r"^[^\W\d_][\w'’.\-]*( [^\W\d_][\w'’.\-]*){1,3}$")

_RECRUITER = re.compile(r"recruit|talent acquisition|talent partner|sourcer|sourcing|staffing", re.I)
_MANAGER = re.compile(r"engineering manager|manager,? (of )?(software )?(engineering|development)|development manager|software manager", re.I)
_LEADER = re.compile(
    r"\b(head|director|vp|vice president|chief)\b.*\b(engineering|technology|technical|software|platform|infrastructure|product)\b"
    r"|\b(cto|co-?founder|founder|ceo)\b",
    re.I,
)
_ENGINEER = re.compile(r"engineer|developer|programmer", re.I)

_ORDER = {"recruiter": 0, "hiring_manager": 1, "leader": 2, "engineer": 3}


def classify(title: str) -> str:
    """Plain rules on a job title. Anything that is not clearly hiring-related is 'other' and is not used."""
    if _RECRUITER.search(title):
        return "recruiter"
    if _MANAGER.search(title):
        return "hiring_manager"
    if _LEADER.search(title):
        return "leader"
    if _ENGINEER.search(title):
        return "engineer"
    return "other"


def _clean(text: object, limit: int) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", re.sub(r"\s+", " ", str(text or ""))).strip()[:limit]


def _good_name(name: str) -> bool:
    return bool(_NAME.fullmatch(name)) and classify(name) == "other"


def rank(contacts: list[dict]) -> list[dict]:
    """Drops contacts who are not hiring-related and orders the rest. A verified email breaks ties."""
    usable = [c for c in contacts if c["kind"] in _ORDER]

    def key(c: dict):
        technical = 0 if re.search(r"technical|engineering|software", c["title"], re.I) else 1
        return (_ORDER[c["kind"]], technical, 0 if c.get("emailVerified") else 1, -int(c.get("emailConfidence", 0)))

    return sorted(usable, key=key)[:MAX_CONTACTS]


def from_hunter(data: dict) -> list[dict]:
    out: list[dict] = []
    for item in data.get("emails", []) or []:
        if not isinstance(item, dict):
            continue
        email = _clean(item.get("value"), 120)
        first, last = _clean(item.get("first_name"), 40), _clean(item.get("last_name"), 40)
        name = f"{first} {last}".strip()
        title = _clean(item.get("position") or item.get("position_raw"), 120)
        verification = item.get("verification") if isinstance(item.get("verification"), dict) else {}
        status = str(verification.get("status", ""))
        if not _EMAIL.fullmatch(email) or not first or not last or not title or status == "invalid":
            continue
        profile = _clean(item.get("linkedin"), 200)
        if profile and not profile.startswith("http"):
            profile = "https://" + profile
        try:
            confidence = max(0, min(100, int(item.get("confidence") or 0)))
        except (TypeError, ValueError):
            confidence = 0
        sources = item.get("sources") if isinstance(item.get("sources"), list) else []
        source_url = ""
        if sources and isinstance(sources[0], dict):
            candidate = _clean(sources[0].get("uri"), 300)
            source_url = candidate if re.fullmatch(r"https?://\S+", candidate) else ""
        out.append({
            "name": name, "title": title, "kind": classify(title), "email": email,
            "emailConfidence": confidence, "emailVerified": status == "valid",
            "profileUrl": profile if _PROFILE.fullmatch(profile) else "", "source": "hunter", "sourceUrl": source_url,
        })
    return out


def from_web(results: list[dict], company: str) -> list[dict]:
    """Reads search results for public professional profiles: 'Jane Doe - Technical Recruiter - Acme | LinkedIn'."""
    company_word = next((w for w in re.findall(r"[A-Za-z0-9]+", company) if len(w) >= 3), company.lower())
    out: list[dict] = []
    seen: set[str] = set()
    for r in results:
        url = _clean(r.get("url"), 300)
        if not _PROFILE.fullmatch(url):
            continue
        heading = _clean(r.get("title"), 250)
        heading = re.sub(r"\s*[|·]\s*LinkedIn.*$", "", heading, flags=re.I)
        parts = [p.strip() for p in re.split(r"\s[-–—]\s", heading) if p.strip()]
        if len(parts) < 3:
            continue  # without a name, a title and a company there is nothing to check
        name, title = parts[0], parts[1]
        if company_word.lower() not in " ".join(parts[2:]).lower() or not _good_name(name) or name.lower() in seen:
            continue
        seen.add(name.lower())
        out.append({
            "name": name[:80], "title": title[:120], "kind": classify(title), "email": "", "emailConfidence": 0,
            "emailVerified": False, "profileUrl": url, "source": "web", "sourceUrl": url,
        })
    return out


@dataclass
class Found:
    contacts: list[dict] = field(default_factory=list)
    source: str = "none"
    warnings: list[str] = field(default_factory=list)
    cached: bool = False


def _fresh(fetched_at: str, days: int) -> bool:
    try:
        when = datetime.fromisoformat(fetched_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    return datetime.now(timezone.utc) - when < timedelta(days=days)


def find(
    profile_id: str,
    company: str,
    *,
    hunter_key: str,
    search_key: str,
    hunter_calls_left: int,
    search_credits_left: int,
    hunter_get=None,
    search_post=None,
    on_hunter_call=lambda: None,
    on_search=lambda n: None,
) -> Found:
    """Contacts for one company. Results are cached per company, so several roles there cost one lookup."""
    slug = store.brief_id(company)
    cached = store.get_contacts_cache(profile_id, slug)
    hunter_available = bool(hunter_key) and hunter_calls_left > 0
    # An older result made without Hunter is looked up again once Hunter is available.
    if cached and (cached.get("hunterTried") or not hunter_available):
        days = CACHE_DAYS_FOUND if cached.get("contacts") else CACHE_DAYS_EMPTY
        if _fresh(str(cached.get("fetchedAt", "")), days):
            return Found(cached.get("contacts", []), str(cached.get("source", "none")), list(cached.get("warnings", [])), True)

    warnings: list[str] = []
    contacts: list[dict] = []
    source = "none"
    looked = False  # a lookup actually ran, so the outcome (even an empty one) is worth remembering
    hunter_tried = False

    if not hunter_key:
        warnings.append("Hunter is off: add hunterApiKey to the job-copilot/keys secret to get email addresses.")
    elif hunter_calls_left <= 0:
        warnings.append("Hunter's monthly call cap is used up, so email addresses were not looked up.")
    else:
        try:
            try:
                data = hunter.domain_search(hunter_key, company, department=HUNTER_DEPARTMENTS, get=hunter_get or hunter._get)
            except hunter.HunterBadParams:
                data = hunter.domain_search(hunter_key, company, get=hunter_get or hunter._get)
            on_hunter_call()
            looked = hunter_tried = True
            contacts = rank(from_hunter(data))
            source = "hunter" if contacts else "none"
            if not contacts:
                warnings.append("Hunter had no hiring-related people for this company.")
        except hunter.HunterError as error:
            warnings.append(str(error))

    if not contacts:
        if not search_key:
            warnings.append("Web search is off (no searchApiKey), so no profiles were looked up.")
        elif search_credits_left < 2:
            warnings.append("This month's search credit budget is used up, so profiles were not looked up.")
        else:
            made = 0
            raw: list[dict] = []
            for q in (f'"{company}" technical recruiter talent acquisition', f'"{company}" engineering manager software'):
                try:
                    raw += tavily.search(search_key, q, ["linkedin.com"], max_results=SEARCH_RESULTS,
                                         post=search_post or tavily._post)
                    made += 1
                except tavily.SearchQuotaExceeded as error:
                    warnings.append(str(error))
                    break
                except tavily.SearchError as error:
                    made += 1
                    warnings.append(f"A profile search failed: {error}")
            if made:
                on_search(made)
                looked = True
            contacts = rank(from_web(raw, company))
            source = "web" if contacts else "none"
            if not contacts:
                warnings.append("No public profiles of recruiters or engineering managers were found.")

    if looked:
        store.put_contacts_cache(profile_id, slug, contacts, source, warnings, hunter_tried)
    return Found(contacts, source, warnings)
