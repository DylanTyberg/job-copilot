"""Finds companies and postings the watchlist doesn't cover, using web search restricted to job-board hosts.

Two kinds of finds:
  * a result on Greenhouse, Lever, Ashby, Workable or SmartRecruiters reveals a company board token. The scout
    then reads that company's whole board, so one hit surfaces every opening there.
  * a result on other hosts that publish single postings (Jobvite, Rippling, ...) becomes a
    posting directly, scored from the page text.
"""
import hashlib
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

from app.models import Preferences

from . import filtering, tavily
from .ats import MAX_DESCRIPTION_CHARS, Job

# Where each board type lives. Searching one group at a time keeps one site from crowding out the others.
BOARD_HOSTS = {
    "greenhouse": ["boards.greenhouse.io", "job-boards.greenhouse.io"],
    "lever": ["jobs.lever.co"],
    "ashby": ["jobs.ashbyhq.com"],
}
# Hosts where each page is one posting but there is no per-company API we read.
WEB_HOSTS = [
    "apply.workable.com",
    "jobs.smartrecruiters.com",
    "jobs.jobvite.com",
    "ats.rippling.com",
    "jobs.gem.com",
    "jobs.polymer.co",
    "workatastartup.com",
]
GROUPS: list[tuple[str, list[str]]] = [*BOARD_HOSTS.items(), ("web", WEB_HOSTS)]

_TOKEN = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
_NOT_TOKENS = {"embed", "jobs", "job", "careers", "api", "v1", "boards", "j", "oneclick-ui", "company", "www", "apply"}
_SMARTRECRUITERS_HOSTS = {"jobs.smartrecruiters.com", "careers.smartrecruiters.com"}


@dataclass
class Found:
    boards: dict[str, dict] = field(default_factory=dict)  # companyKey -> {ats, token, title, url}
    web_jobs: list[Job] = field(default_factory=list)


def board_from_url(url: str) -> tuple[str, str] | None:
    """('greenhouse', 'acme') for a posting URL on a supported board host, else None."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    segments = [s for s in parsed.path.split("/") if s]
    token = ""
    ats = ""
    if host in BOARD_HOSTS["greenhouse"]:
        ats = "greenhouse"
        token = parse_qs(parsed.query).get("for", [""])[0] if segments[:1] == ["embed"] else (segments[0] if segments else "")
    elif host in BOARD_HOSTS["lever"]:
        ats, token = "lever", segments[0] if segments else ""
    elif host in BOARD_HOSTS["ashby"]:
        ats, token = "ashby", segments[0] if segments else ""
    elif host == "apply.workable.com":
        ats, token = "workable", segments[0] if segments else ""
    elif host.endswith(".workable.com") and host.count(".") == 2:
        ats, token = "workable", host.split(".")[0]  # old style: acme.workable.com/jobs/123
    elif host in _SMARTRECRUITERS_HOSTS:
        ats = "smartrecruiters"
        # jobs.smartrecruiters.com/Acme/12345-title, or /oneclick-ui/company/Acme/...
        if segments[:2] == ["oneclick-ui", "company"] and len(segments) > 2:
            token = segments[2]
        else:
            token = segments[0] if segments else ""
    if not ats or token.lower() in _NOT_TOKENS or not _TOKEN.match(token):
        return None
    return ats, token


def _is_web_host(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in WEB_HOSTS)


def pretty_name(token: str) -> str:
    return " ".join(word.capitalize() for word in re.split(r"[-_.]+", token) if word) or token


def _roles_for_query(prefs: Preferences) -> list[str]:
    return [r for r in prefs.targetRoles[:8]] or ["Software Engineer"]


def _places_for_query(prefs: Preferences) -> list[str]:
    places = []
    for place in prefs.locations[:4]:
        city = re.sub(r"\(.*?\)", "", place.split(",")[0]).strip()
        places.append(city.lower() if city.lower().startswith("remote") or not city else city)
    return places or ["remote"]


def build_queries(prefs: Preferences) -> list[tuple[str, list[str], bool]]:
    """Every (query, hosts, wants_page_text) the discovery can run, in a stable order.

    Consecutive queries differ in host group, so a run of a few queries samples all of them.
    """
    modifiers = ["", *prefs.discoveryKeywords[:6]]
    queries = []
    for modifier in modifiers:
        for role in _roles_for_query(prefs):
            for place in _places_for_query(prefs):
                text = " ".join(part for part in (role, modifier, place, "job") if part)
                for name, hosts in GROUPS:
                    queries.append((text, hosts, name == "web"))
    return queries


def pick_queries(all_queries: list, cursor: int, count: int) -> tuple[list, int]:
    """The next `count` queries, wrapping around, and the new cursor."""
    if not all_queries or count <= 0:
        return [], cursor
    start = cursor % len(all_queries)
    chosen = [all_queries[(start + i) % len(all_queries)] for i in range(min(count, len(all_queries)))]
    return chosen, (start + len(chosen)) % len(all_queries)


def _clean_title(title: str) -> str:
    # "Software Engineer - Acme | Workable" -> keep the whole string; the model extracts the real title.
    return re.sub(r"\s+", " ", title or "").strip()[:200]


def web_job(result: dict) -> Job | None:
    url = result.get("url", "")
    if not re.match(r"^https?://\S+$", url):
        return None
    text = (result.get("raw_content") or result.get("content") or "").strip()
    return Job(
        key="web:" + hashlib.sha1(url.encode()).hexdigest()[:16],
        company="",
        title=_clean_title(result.get("title", "")),
        url=url,
        ats="web",
        description=text[:MAX_DESCRIPTION_CHARS],
    )


def run_queries(api_key: str, queries: list, prefs: Preferences, post=tavily._post) -> tuple[Found, int, list[str]]:
    """Runs the queries. Returns (finds, searches_made, warnings). Stops early if the quota is hit."""
    found = Found()
    made = 0
    warnings: list[str] = []
    for text, hosts, wants_text in queries:
        try:
            results = tavily.search(api_key, text, hosts, raw_content=wants_text, post=post)
        except tavily.SearchQuotaExceeded as error:
            warnings.append(f"Discovery stopped: {error}")
            break
        except tavily.SearchError as error:
            warnings.append(f"Search failed: {error}")
            if "API key" in str(error):
                break
            continue
        made += 1
        for result in results:
            url = result.get("url", "")
            board = board_from_url(url)
            if board:
                ats, token = board
                key = f"{ats}:{token}"
                entry = found.boards.setdefault(
                    key, {"ats": ats, "token": token, "title": _clean_title(result.get("title", "")), "url": url, "hits": 0}
                )
                entry["hits"] += 1
            elif _is_web_host(url):
                title = _clean_title(result.get("title", ""))
                # Cheap pre-check on the page title so obvious non-matches never reach the model.
                if filtering.title_matches(title, prefs.targetRoles) and not filtering.has_avoided_word(
                    title, prefs.avoidTitleWords
                ):
                    job = web_job(result)
                    if job:
                        found.web_jobs.append(job)
    return found, made, warnings
