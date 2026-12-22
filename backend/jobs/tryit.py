"""Scores one posting on demand without saving it, and explains the result.

Used by the "Try a posting" box. It follows the same path as a scan: known job boards (Greenhouse, Lever,
Ashby) are read through their public APIs, any other page is fetched as text, and pasted text is used as is.
The answer includes which free filters would have skipped the posting and how many ranking points it earns.
"""
import hashlib
import ipaddress
import re
import socket
import urllib.error
import urllib.request
from datetime import datetime, timezone
from urllib.parse import urlparse

from app import spend, store
from app.models import Preferences, TryRequest

from . import ats, discovery, filtering, ranking, scoring
from .ats import USER_AGENT, Job, html_to_text

MAX_PAGE_BYTES = 1_000_000
PAGE_TIMEOUT = 10


class TryError(Exception):
    """A problem the person can fix; the message is shown to them."""


# ------------------------------------------------------------ safe page fetch

def _public_host(host: str) -> bool:
    """False for anything that resolves to a private, loopback, link-local or otherwise internal address."""
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except OSError:
        return False
    for raw in addresses:
        ip = ipaddress.ip_address(raw.split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return bool(addresses)


def _check_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or not _public_host(parsed.hostname):
        raise TryError("That address cannot be fetched. Paste the posting text instead.")


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_page_text(url: str) -> str:
    _check_url(url)
    opener = urllib.request.build_opener(_CheckedRedirects)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain"})
    try:
        with opener.open(request, timeout=PAGE_TIMEOUT) as response:
            kind = response.headers.get_content_type()
            if not (kind.startswith("text/") or kind == "application/xhtml+xml"):
                raise TryError("That link is not a web page. Paste the posting text instead.")
            raw = response.read(MAX_PAGE_BYTES)
            charset = response.headers.get_content_charset() or "utf-8"
    except TryError:
        raise
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        raise TryError(f"Could not open that link ({error}). Paste the posting text instead.") from error
    text = raw.decode(charset, errors="replace")
    return html_to_text(text) if kind != "text/plain" else text


# ---------------------------------------------------------------- find the job

_BOARD_LINKS = [
    (re.compile(r"^https?://(?:boards|job-boards)\.greenhouse\.io/([A-Za-z0-9_-]+)/jobs/(\d+)", re.I), "greenhouse"),
    (re.compile(r"^https?://jobs\.lever\.co/([A-Za-z0-9_-]+)/([0-9a-f-]{36})", re.I), "lever"),
    (re.compile(r"^https?://jobs\.ashbyhq\.com/([A-Za-z0-9_.-]+)/([0-9a-f-]{36})", re.I), "ashby"),
    (re.compile(r"^https?://apply\.workable\.com/([A-Za-z0-9_-]+)/j/([A-Za-z0-9]+)", re.I), "workable"),
    (re.compile(r"^https?://(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_.-]+)/(\d{6,})", re.I), "smartrecruiters"),
]


def board_link(url: str) -> tuple[str, str, str] | None:
    """(ats, token, job id) when the link is a posting on a supported job board."""
    for pattern, name in _BOARD_LINKS:
        match = pattern.match(url)
        if match:
            return name, match.group(1), match.group(2)
    return None


def _board_details(req: TryRequest, get) -> Job | None:
    """When you give a board link and the posting text, the link still supplies the title, company, place and date.
    If the board can't be read or the posting is gone, the pasted text is used alone."""
    link = board_link(req.url)
    if not link:
        return None
    name, token, job_id = link
    try:
        jobs = ats.fetch_company("", name, token, get)
    except Exception:
        return None
    found = next((j for j in jobs if j.key.split(":")[-1].lower() == job_id.lower()), None)
    if found is None:
        return None
    found.description = req.text[: ats.MAX_DESCRIPTION_CHARS]  # the text you pasted wins over the board's
    found.detail_url = ""
    found.company = found.company or discovery.pretty_name(token)
    found.source = "watchlist"
    found.company_key = f"{name}:{token.lower()}"
    return found


def find_job(req: TryRequest, get=ats.http_get, fetch=fetch_page_text) -> Job:
    if req.text:
        text = req.text
        details = _board_details(req, get) if req.url else None
        if details:
            return details
    else:
        link = board_link(req.url)
        if link:
            name, token, job_id = link
            try:
                jobs = ats.fetch_company("", name, token, get)
            except ats.BoardError as error:
                raise TryError(f"Could not read that job board: {error}") from error
            found = next((j for j in jobs if j.key.split(":")[-1].lower() == job_id.lower()), None)
            if found is None:
                raise TryError("That posting is not on the board any more. It may have been filled or closed.")
            ats.load_description(found, get)
            found.company = found.company or discovery.pretty_name(token)
            found.source = "watchlist"
            found.company_key = f"{name}:{token.lower()}"
            return found
        text = fetch(req.url)
        if len(text.strip()) < 200:
            raise TryError("That page has almost no readable text (many job sites need a browser). Paste the posting text instead.")
    digest = hashlib.sha1((req.url + text[:500]).encode()).hexdigest()[:12]
    return Job(
        key=f"try:{digest}", company=req.company, title=req.title, url=req.url, ats="web",
        description=text[: ats.MAX_DESCRIPTION_CHARS], source="web",
    )


# ------------------------------------------------------------------ explain

def filters_that_apply(job: Job, prefs: Preferences, now: datetime | None = None) -> list[str]:
    """What a scan would skip for free. Empty means the posting would reach the model."""
    out: list[str] = []
    if job.title and not filtering.title_ok(job.title, prefs):
        out.append("The title does not match any of your target roles" + ("." if not prefs.broadTitles else " or look like software work."))
    if job.title and filtering.has_avoided_word(job.title, prefs.avoidTitleWords):
        out.append("The title contains one of your skip-title words.")
    if (job.location or job.workplace) and not filtering.location_ok(job, prefs):
        out.append("The location does not match your preferences.")
    if not filtering.fresh_enough(job, prefs, now):
        out.append(f"It was posted more than {prefs.maxPostingAgeDays} days ago.")
    if prefs.maxYearsExperience is not None:
        needed = filtering.required_years(job.description)
        if needed > prefs.maxYearsExperience:
            out.append(f"It asks for {needed}+ years; your limit is {prefs.maxYearsExperience}.")
    hit = ranking.avoid_hit(job, prefs)
    if hit:
        out.append(f'It mentions "{hit}", one of your avoid keywords.')
    return out


def evaluate(profile_id: str, job: Job, client, model_id: str) -> dict:
    """Scores a job that is already in hand and explains the result."""
    prefs = store.get_preferences(profile_id)
    facts = store.list_facts(profile_id)
    now = datetime.now(timezone.utc)

    skipped_by = filters_that_apply(job, prefs, now)
    points = ranking.full_points(job, prefs, now)
    try:
        scored = scoring.score_job(client, model_id, job, prefs, facts)
    except scoring.ModelCallError as error:
        spend.record(profile_id, error.usage)
        raise TryError(f"The model's answer was unusable ({error}). Try again.") from error
    cost = spend.record(profile_id, scored.usage)
    a = scored.assessment
    return {
        "company": job.company or a.company,
        "title": job.title or a.jobTitle,
        "url": job.url,
        "points": points.total,
        "signals": points.notes,
        "wouldBeSkipped": skipped_by,
        "assessment": a.model_dump(),
        "factsShown": [{"factId": f.factId, "title": f.title} for f in scored.shown],
        "costMicros": cost,
    }


def run(profile_id: str, req: TryRequest, client, model_id: str, *, get=ats.http_get, fetch=fetch_page_text) -> dict:
    job = find_job(req, get, fetch)
    if req.company and not job.company:
        job.company = req.company
    if req.title and not job.title:
        job.title = req.title
    return evaluate(profile_id, job, client, model_id)
