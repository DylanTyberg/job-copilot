"""Fetches public job boards (Greenhouse, Lever, Ashby, SmartRecruiters, Workable) and normalizes them to one shape.

These APIs need no credentials. Greenhouse's and SmartRecruiters' list endpoints omit descriptions,
so descriptions are fetched per job, and only for postings that survive the cheap filters.
"""
import html
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Callable
from urllib.parse import quote

USER_AGENT = "job-copilot/1.0 (personal job search)"
MAX_DESCRIPTION_CHARS = 7000

Getter = Callable[[str], object]


class BoardError(Exception):
    """A board could not be read. The message is shown to the user."""


@dataclass
class Job:
    key: str
    company: str
    title: str
    url: str
    ats: str
    location: str = ""
    workplace: str = ""  # remote | hybrid | onsite | ""
    posted_at: str = ""
    salary: str = ""
    description: str = ""
    # Greenhouse and SmartRecruiters: where to fetch the description when this job is worth scoring.
    detail_url: str = ""
    # Set by the scout: where the job came from and which board it belongs to ("greenhouse:acme").
    source: str = "watchlist"
    company_key: str = ""
    # Set by the entry-level check: "open", "neutral" or "closed", and the phrase or years behind it.
    level: str = ""
    level_note: str = ""


def http_get(url: str) -> object:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise BoardError("board not found (check the board token)") from error
        raise BoardError(f"HTTP {error.code}") from error
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        raise BoardError(f"could not read board ({error})") from error


class _Text(HTMLParser):
    BLOCKS = {"p", "br", "li", "div", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "ul", "ol"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def html_to_text(raw: str) -> str:
    parser = _Text()
    parser.feed(raw or "")
    text = "".join(parser.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _clip(text: str) -> str:
    return text[:MAX_DESCRIPTION_CHARS]


def _workplace(value: str, location: str = "") -> str:
    text = (value or "").lower().replace("-", "")
    if "remote" in text:
        return "remote"
    if "hybrid" in text:
        return "hybrid"
    if "onsite" in text or "on site" in text:
        return "onsite"
    return "remote" if "remote" in (location or "").lower() else ""


def _http_url(url: str) -> str:
    return url if isinstance(url, str) and re.match(r"^https?://\S+$", url) else ""


# -------------------------------------------------------------- greenhouse

def greenhouse(company: str, token: str, get: Getter = http_get) -> list[Job]:
    data = get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs")
    jobs = []
    for item in (data or {}).get("jobs", []):
        location = (item.get("location") or {}).get("name", "")
        url = _http_url(item.get("absolute_url", ""))
        if not url:
            continue
        jobs.append(
            Job(
                key=f"greenhouse:{token}:{item['id']}",
                company=company or item.get("company_name") or "",
                title=(item.get("title") or "").strip(),
                url=url,
                ats="greenhouse",
                location=location,
                workplace=_workplace("", location),
                posted_at=item.get("first_published") or item.get("updated_at") or "",
                detail_url=f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{item['id']}",
            )
        )
    return jobs


def load_description(job: Job, get: Getter = http_get) -> None:
    """Fills in the description for boards that don't send it in the list."""
    if job.description or not job.detail_url:
        return
    detail = get(job.detail_url)
    if job.ats == "smartrecruiters":
        job.description = _clip(_smartrecruiters_text(detail))
        return
    # Greenhouse sends HTML escaped as entities, so unescape once before parsing the tags.
    job.description = _clip(html_to_text(html.unescape((detail or {}).get("content", ""))))


# -------------------------------------------------------------------- lever

def lever(company: str, token: str, get: Getter = http_get) -> list[Job]:
    data = get(f"https://api.lever.co/v0/postings/{token}?mode=json")
    jobs = []
    for item in data or []:
        url = _http_url(item.get("hostedUrl", ""))
        if not url:
            continue
        categories = item.get("categories") or {}
        created = item.get("createdAt")
        posted = (
            datetime.fromtimestamp(created / 1000, tz=timezone.utc).isoformat(timespec="seconds")
            if isinstance(created, (int, float))
            else ""
        )
        location = categories.get("location") or ""
        jobs.append(
            Job(
                key=f"lever:{token}:{item['id']}",
                company=company,
                title=(item.get("text") or "").strip(),
                url=url,
                ats="lever",
                location=location,
                workplace=_workplace(item.get("workplaceType", ""), location),
                posted_at=posted,
                description=_clip(item.get("descriptionPlain") or html_to_text(item.get("description", ""))),
            )
        )
    return jobs


# -------------------------------------------------------------------- ashby

def ashby(company: str, token: str, get: Getter = http_get) -> list[Job]:
    data = get(f"https://api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=true")
    jobs = []
    for item in (data or {}).get("jobs", []):
        if item.get("isListed") is False:
            continue
        url = _http_url(item.get("jobUrl", ""))
        if not url:
            continue
        location = item.get("location") or ""
        compensation = item.get("compensation") or {}
        jobs.append(
            Job(
                key=f"ashby:{token}:{item['id']}",
                company=company,
                title=(item.get("title") or "").strip(),
                url=url,
                ats="ashby",
                location=location,
                # workplaceType is more reliable than isRemote, which is also set when only some offices are remote
                workplace=_workplace(item.get("workplaceType", ""), location),
                posted_at=item.get("publishedAt") or "",
                salary=compensation.get("scrapeableCompensationSalarySummary") or "",
                description=_clip(item.get("descriptionPlain") or html_to_text(item.get("descriptionHtml", ""))),
            )
        )
    return jobs


# ------------------------------------------------------------ smartrecruiters

SMARTRECRUITERS_PAGE = 100
SMARTRECRUITERS_MAX_POSTINGS = 400  # per company, so one huge employer cannot use up the scan's time
SMARTRECRUITERS_COUNTRY = "us"  # this app searches US roles; the filter drops the rest anyway, so ask only for these


def _smartrecruiters_text(detail) -> str:
    sections = (((detail or {}).get("jobAd") or {}).get("sections")) or {}
    parts = []
    for name in ("jobDescription", "qualifications", "additionalInformation"):
        section = sections.get(name) or {}
        text = html_to_text(section.get("text", ""))
        if text:
            title = (section.get("title") or "").strip()
            parts.append(f"{title}\n{text}" if title else text)
    return "\n\n".join(parts)


def _smartrecruiters_place(location: dict) -> tuple[str, str]:
    """(place text, workplace) from a SmartRecruiters location object."""
    location = location or {}
    full = location.get("fullLocation")
    if not isinstance(full, str) or not full.strip():
        country = (location.get("country") or "").upper()
        full = ", ".join(part for part in (location.get("city"), location.get("region"), country) if part)
    workplace = "remote" if location.get("remote") else "hybrid" if location.get("hybrid") else ""
    return full.strip(), workplace


def smartrecruiters(company: str, token: str, get: Getter = http_get) -> list[Job]:
    jobs: list[Job] = []
    offset = 0
    while offset < SMARTRECRUITERS_MAX_POSTINGS:
        data = get(
            f"https://api.smartrecruiters.com/v1/companies/{quote(token)}/postings"
            f"?limit={SMARTRECRUITERS_PAGE}&offset={offset}&country={SMARTRECRUITERS_COUNTRY}"
        ) or {}
        page = data.get("content") or []
        for item in page:
            posting_id = str(item.get("id") or "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", posting_id):
                continue
            place, workplace = _smartrecruiters_place(item.get("location"))
            jobs.append(
                Job(
                    key=f"smartrecruiters:{token}:{posting_id}",
                    company=company or ((item.get("company") or {}).get("name") or ""),
                    title=(item.get("name") or "").strip(),
                    url=f"https://jobs.smartrecruiters.com/{quote(token)}/{posting_id}",
                    ats="smartrecruiters",
                    location=place,
                    workplace=_workplace(workplace, place),
                    posted_at=item.get("releasedDate") or "",
                    detail_url=f"https://api.smartrecruiters.com/v1/companies/{quote(token)}/postings/{posting_id}",
                )
            )
        offset += SMARTRECRUITERS_PAGE
        if not page or offset >= int(data.get("totalFound") or 0):
            break
    return jobs


# ----------------------------------------------------------------- workable

def _workable_place(item: dict) -> str:
    first = next((loc for loc in (item.get("locations") or []) if isinstance(loc, dict) and not loc.get("hidden")), {})
    parts = [item.get("city") or first.get("city"), item.get("state") or first.get("region"), item.get("country") or first.get("country")]
    return ", ".join(str(p) for p in parts if p)


def workable(company: str, token: str, get: Getter = http_get) -> list[Job]:
    data = get(f"https://apply.workable.com/api/v1/widget/accounts/{quote(token)}?details=true") or {}
    name = company or data.get("name") or ""
    jobs = []
    for item in data.get("jobs") or []:
        shortcode = str(item.get("shortcode") or "")
        url = _http_url(item.get("shortlink") or "") or _http_url(item.get("url") or "")
        if not shortcode or not url:
            continue
        place = _workable_place(item)
        remote = bool(item.get("telecommuting"))
        description = item.get("full_description") or item.get("description") or ""
        jobs.append(
            Job(
                key=f"workable:{token}:{shortcode}",
                company=name,
                title=(item.get("title") or "").strip(),
                url=url,
                ats="workable",
                location=place,
                workplace="remote" if remote else "",
                posted_at=item.get("published_on") or item.get("created_at") or "",
                description=_clip(html_to_text(html.unescape(description))),
            )
        )
    return jobs


FETCHERS = {
    "greenhouse": greenhouse, "lever": lever, "ashby": ashby, "smartrecruiters": smartrecruiters, "workable": workable,
}


def fetch_company(company: str, ats: str, token: str, get: Getter = http_get) -> list[Job]:
    fetcher = FETCHERS.get(ats)
    if fetcher is None:
        raise BoardError(f'"{ats}" boards are not supported yet')
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", token or ""):
        raise BoardError("board token is missing or has unexpected characters")
    return fetcher(company, token, get)
