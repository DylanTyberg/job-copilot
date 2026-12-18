"""The role scout: discover boards, read them, filter cheaply, score the rest, save, alert."""
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse

import boto3
from botocore.config import Config

from app import store
from app.models import DiscoveredCompany, Posting, Preferences, ScanStatus

from . import ats, discovery, filtering, scoring, tavily

log = logging.getLogger(__name__)

MAX_SCORED_PER_RUN = int(os.environ.get("SCOUT_MAX_SCORED", "60"))
ALERT_SCORE = int(os.environ.get("ALERT_SCORE", "80"))
# Basic Tavily searches per scan (1 credit each). At 2 scans a weekday and 1 a weekend day that is
# about 53 scans a month, so 8 per scan uses roughly 420 of the 1,000 free monthly credits.
DISCOVERY_QUERIES_PER_RUN = int(os.environ.get("DISCOVERY_QUERIES_PER_RUN", "8"))
# Hard stop on search credits per calendar month, leaving room for briefs and contact lookups later.
TAVILY_MONTHLY_CREDITS = int(os.environ.get("TAVILY_MONTHLY_CREDITS", "600"))
MAX_ACTIVE_DISCOVERED = int(os.environ.get("MAX_ACTIVE_DISCOVERED", "150"))
WORKERS = 4
BATCH = 16
# If this many scoring calls fail in a row, something systemic is wrong (permissions, model id).
STOP_AFTER_FAILURES = 8
FETCH_WORKERS = 8
# Stop starting new work when this little time remains, so the final status always gets written.
SAFETY_SECONDS = 90


@dataclass
class Board:
    key: str
    ats: str
    token: str
    name: str
    source: str  # watchlist | discovered


def _bedrock():
    return boto3.client("bedrock-runtime", config=Config(retries={"max_attempts": 8, "mode": "adaptive"}, read_timeout=120))


def _search_key() -> str:
    try:
        from app.secrets import get_secret

        return get_secret("searchApiKey")
    except Exception:
        log.warning("could not read the search key", exc_info=True)
        return ""


def _alert(posts: list[Posting]) -> None:
    topic = os.environ.get("ALERTS_TOPIC_ARN")
    if not topic or not posts:
        return
    app_url = os.environ.get("APP_URL", "")
    lines = [f"{p.score}  {p.company}: {p.title}\n    {p.summary}\n    {p.url}" for p in posts[:10]]
    body = "\n\n".join(lines) + (f"\n\nSee all of them: {app_url}" if app_url else "")
    boto3.client("sns").publish(
        TopicArn=topic,
        Subject=f"Job Copilot: {len(posts)} strong new role{'s' if len(posts) != 1 else ''}"[:100],
        Message=body,
        MessageAttributes={"severity": {"DataType": "String", "StringValue": "info"}},
    )


def run(
    profile_id: str,
    *,
    get=ats.http_get,
    client=None,
    model_id: str | None = None,
    seconds_left=lambda: 10**6,
    search_key=None,
    search_post=tavily._post,
) -> ScanStatus:
    status = ScanStatus(state="running", startedAt=store._now())
    store.put_scan(profile_id, status)
    try:
        _scan(profile_id, status, get, client, model_id or os.environ["BEDROCK_MODEL_ID"], seconds_left, search_key or _search_key, search_post)
        status.state = "done"
    except Exception as error:
        log.exception("scan failed")
        status.state = "error"
        status.warnings.append(f"Scan failed: {error}"[:300])
        raise
    finally:
        status.finishedAt = store._now()
        store.put_scan(profile_id, status)
    return status


def _discover(profile_id, prefs: Preferences, status: ScanStatus, known: dict[str, DiscoveredCompany],
              watch_keys: set[str], search_key, search_post) -> list[ats.Job]:
    """Runs this scan's share of searches. Registers new boards in `known`; returns single web postings."""
    key = search_key()
    if not key:
        status.warnings.append("Discovery is off: add your Tavily key as searchApiKey in the job-copilot/keys secret.")
        return []
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    room = TAVILY_MONTHLY_CREDITS - store.search_credits_used(profile_id, month)
    count = min(DISCOVERY_QUERIES_PER_RUN, max(room, 0))
    if count <= 0:
        status.warnings.append(f"Discovery paused: this month's {TAVILY_MONTHLY_CREDITS} search credit budget is used up.")
        return []

    queries, next_cursor = discovery.pick_queries(discovery.build_queries(prefs), store.get_cursor(profile_id), count)
    found, made, warnings = discovery.run_queries(key, queries, prefs, post=search_post)
    status.warnings += warnings
    status.searches = made
    if made:
        store.add_search_credits(profile_id, month, made)
    store.put_cursor(profile_id, next_cursor)

    now = store._now()
    active = sum(1 for c in known.values() if c.status == "active")
    full = False
    for company_key, info in found.boards.items():
        if company_key in watch_keys:
            continue
        existing = known.get(company_key)
        if existing:
            updated = existing.model_copy(update={"lastSeenAt": now, "hits": existing.hits + info["hits"]})
        elif active >= MAX_ACTIVE_DISCOVERED:
            full = True
            continue
        else:
            updated = DiscoveredCompany(
                companyKey=company_key, ats=info["ats"], token=info["token"], name=discovery.pretty_name(info["token"]),
                firstSeenAt=now, lastSeenAt=now, hits=info["hits"], sampleTitle=info["title"], sampleUrl=info["url"],
            )
            active += 1
            status.newCompanies += 1
        known[company_key] = updated
        store.put_discovered(profile_id, updated)
    if full:
        status.warnings.append(f"Already tracking {MAX_ACTIVE_DISCOVERED} discovered companies; ignore some to make room.")

    unique = {job.key: job for job in found.web_jobs}
    status.webResults = len(unique)
    return list(unique.values())


def _scan(profile_id, status: ScanStatus, get, client, model_id, seconds_left, search_key, search_post) -> None:
    prefs = store.get_preferences(profile_id)
    facts = store.list_facts(profile_id)
    watch = [c for c in prefs.watchlist if c.ats != "other" and c.boardToken]
    watch_keys = {f"{c.ats}:{c.boardToken}" for c in watch}
    known = {c.companyKey: c for c in store.list_discovered(profile_id)}

    web_jobs: list[ats.Job] = []
    if seconds_left() >= SAFETY_SECONDS:
        web_jobs = _discover(profile_id, prefs, status, known, watch_keys, search_key, search_post)

    boards = [Board(f"{c.ats}:{c.boardToken}", c.ats, c.boardToken, c.name, "watchlist") for c in watch]
    boards += [
        Board(k, c.ats, c.token, c.name, "discovered")
        for k, c in known.items()
        if c.status == "active" and k not in watch_keys
    ]
    status.companies = len(boards)
    if not boards and not web_jobs:
        status.warnings.insert(0, "Nothing to scan. Add companies to the watchlist under Preferences, or set up discovery.")
        return
    if not facts:
        status.warnings.append("The fact bank is empty, so scores are generic. Add facts to personalize them.")

    seen = store.seen_posting_keys(profile_id)

    def fetch(board: Board):
        if seconds_left() < SAFETY_SECONDS:
            return board, None, "out of time"
        try:
            # Greenhouse reports each job's company name, so discovered boards pass no name and use that.
            name = board.name if board.source == "watchlist" else ""
            return board, ats.fetch_company(name, board.ats, board.token, get), None
        except ats.BoardError as error:
            return board, None, str(error)
        except Exception as error:  # a board returning odd data must not stop the scan
            return board, None, f"unexpected response ({error})"

    candidates: list[ats.Job] = []
    out_of_time = False
    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
        for board, jobs, error in pool.map(fetch, boards):
            if jobs is None:
                if error == "out of time":
                    out_of_time = True
                elif board.source == "watchlist":
                    status.warnings.append(f"{board.name}: {error}")
                elif "not found" in (error or ""):
                    store.set_discovered_status(profile_id, board.key, "ignored", note="Board not found")
                continue
            status.postingsSeen += len(jobs)
            if board.source == "discovered" and jobs and jobs[0].company and jobs[0].company != board.name:
                renamed = known[board.key].model_copy(update={"name": jobs[0].company})
                known[board.key] = renamed
                store.put_discovered(profile_id, renamed)
            for job in jobs:
                job.source = board.source
                job.company_key = board.key
                job.company = job.company or (board.name if board.source == "watchlist" else discovery.pretty_name(board.token))
                if job.key not in seen and filtering.is_candidate(job, prefs):
                    candidates.append(job)
    if out_of_time:
        status.warnings.append("Ran out of time before reading every board.")

    for job in web_jobs:
        job.source = "web"
        if job.key not in seen and filtering.location_ok(job, prefs):
            candidates.append(job)

    status.candidates = len(candidates)
    queue = filtering.prioritize(candidates, prefs)

    client = client or _bedrock()
    max_years = prefs.maxYearsExperience

    def work(job: ats.Job):
        """Returns (job, kind, payload): scored / skipped (free) / failed."""
        if seconds_left() < SAFETY_SECONDS:
            return job, "failed", "out of time"
        try:
            ats.load_description(job, get)
            if max_years is not None:
                needed = filtering.required_years(job.description)
                if needed > max_years:
                    return job, "skipped", f"Skipped: asks for {needed}+ years of experience."
            return job, "scored", scoring.score_job(client, model_id, job, prefs, facts)
        except Exception as error:  # one bad posting must not sink the scan
            return job, "failed", f"{type(error).__name__}: {error}"

    strong: list[Posting] = []
    errors: dict[str, int] = {}
    calls = failures = consecutive_failures = 0
    position = 0

    def save(job: ats.Job, *, score: int, summary: str, assessment=None, dismissed: bool = False) -> Posting:
        company = job.company or (assessment.company.strip() if assessment else "") or (urlparse(job.url).hostname or "")
        title = job.title
        if assessment and job.ats == "web" and assessment.jobTitle.strip():
            title = assessment.jobTitle.strip()
        posting = Posting(
            postingKey=job.key,
            company=company,
            title=title or "Untitled role",
            location=job.location,
            workplace=job.workplace or "",
            url=job.url,
            ats=job.ats,
            postedAt=job.posted_at,
            salary=job.salary,
            score=score,
            summary=summary,
            reasons=[] if dismissed or assessment is None else assessment.reasons,
            concerns=[] if dismissed or assessment is None else assessment.concerns,
            # Skipped roles are saved as dismissed so they are not fetched and judged again tomorrow.
            status="dismissed" if dismissed else "new",
            firstSeenAt=store._now(),
            source=job.source,
            companyKey=job.company_key,
        )
        store.put_posting(profile_id, posting)
        return posting

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        # Only model calls count toward the cap, so free skips don't use up the budget.
        while position < len(queue) and calls < MAX_SCORED_PER_RUN and consecutive_failures < STOP_AFTER_FAILURES:
            batch = queue[position : position + min(BATCH, MAX_SCORED_PER_RUN - calls)]
            position += len(batch)
            for job, kind, payload in pool.map(work, batch):
                if kind == "skipped":
                    save(job, score=0, summary=payload, dismissed=True)
                    status.skipped += 1
                    continue
                calls += 1
                if kind == "failed":
                    failures += 1
                    consecutive_failures += 1
                    errors[payload[:250]] = errors.get(payload[:250], 0) + 1
                    log.warning("could not score %s: %s", job.key, payload)
                    continue
                consecutive_failures = 0
                a = payload.assessment
                if a.notAPosting:
                    save(job, score=0, summary="Skipped: not an open job posting.", dismissed=True)
                    status.skipped += 1
                    continue
                posting = save(job, score=a.score, summary=a.summary, assessment=a)
                status.scored += 1
                if a.score >= ALERT_SCORE and not a.dealBreaker:
                    strong.append(posting)

    left = len(queue) - position
    if left > 0:
        status.warnings.append(f"{left} more matching roles were not looked at this scan; they wait for the next one.")
    if failures:
        worst = max(errors, key=errors.get)
        status.warnings.insert(0, f"{failures} posting(s) could not be scored. Most common error: {worst}")
        if consecutive_failures >= STOP_AFTER_FAILURES:
            status.warnings.append(f"Stopped scoring after {STOP_AFTER_FAILURES} failures in a row to avoid wasted calls.")

    status.strong = len(strong)
    if strong:
        strong.sort(key=lambda p: p.score, reverse=True)
        try:
            _alert(strong)
        except Exception as error:
            status.warnings.append(f"Alert email failed: {error}"[:200])
