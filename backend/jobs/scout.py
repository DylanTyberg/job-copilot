"""The role scout: discover boards, read them, filter cheaply, score the rest, save, alert."""
import logging
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse

import boto3
from botocore.config import Config

from app import outreach_start, spend, store
from app.models import DiscoveredCompany, Posting, Preferences, ScanStatus

from . import adzuna, alerts, ats, discovery, filtering, level, ranking, scoring, tavily

log = logging.getLogger(__name__)

MAX_SCORED_PER_RUN = int(os.environ.get("SCOUT_MAX_SCORED", "30"))
# Descriptions are read (free HTTP) for this many times the scoring cap, best base points first.
POOL_MULTIPLIER = 3
# The most postings from one company that go to the model in one scan is the `perCompany` preference. Descriptions are
# read for POOL_MULTIPLIER times that many, so the choice of each company's best role is made on the full text.
# Used to size batches before the first real cost is known: about 2 cents a posting.
DEFAULT_CALL_MICROS = 20_000
ALERT_SCORE = int(os.environ.get("ALERT_SCORE", "80"))
# Basic Tavily searches per scan (1 credit each). At 2 scans a weekday and 1 a weekend day that is
# about 53 scans a month, so 8 per scan uses roughly 420 of the 1,000 free monthly credits.
DISCOVERY_QUERIES_PER_RUN = int(os.environ.get("DISCOVERY_QUERIES_PER_RUN", "8"))
# Hard stop on search credits per calendar month, leaving room for briefs and contact lookups later.
TAVILY_MONTHLY_CREDITS = int(os.environ.get("TAVILY_MONTHLY_CREDITS", "600"))
# Adzuna searches per scan (0 turns it off) and per month. The free plan allows more, so this leaves room.
ADZUNA_CALLS_PER_RUN = int(os.environ.get("ADZUNA_CALLS_PER_RUN", "8"))
ADZUNA_MONTHLY_CALLS = int(os.environ.get("ADZUNA_MONTHLY_CALLS", "800"))
MAX_ACTIVE_DISCOVERED = int(os.environ.get("MAX_ACTIVE_DISCOVERED", "150"))
WORKERS = 4
BATCH = 16
# If this many scoring calls fail in a row, something systemic is wrong (permissions, model id).
STOP_AFTER_FAILURES = 8
FETCH_WORKERS = 8
# Stop starting new work when this little time remains, so the final status always gets written.
SAFETY_SECONDS = 90
# How many of the most common dropped titles or places the scan keeps for each filter.
SAMPLE_SIZE = 12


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


def _adzuna_keys() -> tuple[str, str]:
    try:
        from app.secrets import get_secret

        return get_secret("adzunaAppId"), get_secret("adzunaAppKey")
    except Exception:
        log.warning("could not read the Adzuna keys", exc_info=True)
        return "", ""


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
    adzuna_keys=None,
) -> ScanStatus:
    status = ScanStatus(state="running", startedAt=store._now())
    store.put_scan(profile_id, status)
    try:
        _scan(profile_id, status, get, client, model_id or os.environ["BEDROCK_MODEL_ID"], seconds_left, search_key or _search_key, search_post,
              adzuna_keys or _adzuna_keys)
        status.state = "done"
        # Scored roles above your outreach score get contacts and drafts, in a separate function.
        outreach_start.after_scan(profile_id)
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
    if DISCOVERY_QUERIES_PER_RUN <= 0:
        return []  # switched off in the config; say nothing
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
    # Only boards found by search count toward the limit; harvested boards (scripts/harvest_boards.py) have their own list.
    active = sum(1 for c in known.values() if c.status == "active" and c.origin == "search")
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
        status.warnings.append(f"Already tracking {MAX_ACTIVE_DISCOVERED} companies found by search; ignore some to make room.")

    unique = {job.key: job for job in found.web_jobs}
    status.webResults = len(unique)
    return list(unique.values())


def _adzuna(profile_id, prefs: Preferences, status: ScanStatus, get, adzuna_keys) -> list[ats.Job]:
    """This scan's share of Adzuna searches. Returns the roles found (not yet filtered)."""
    if ADZUNA_CALLS_PER_RUN <= 0:
        return []
    app_id, app_key = adzuna_keys()
    if not app_id or not app_key:
        status.warnings.append("Adzuna is off: add adzunaAppId and adzunaAppKey to the job-copilot/keys secret.")
        return []
    month = "adzuna-" + datetime.now(timezone.utc).strftime("%Y-%m")
    room = ADZUNA_MONTHLY_CALLS - store.usage(profile_id, month)
    if room <= 0:
        status.warnings.append(f"Adzuna paused: this month's {ADZUNA_MONTHLY_CALLS} call budget is used up.")
        return []
    cursor = store.get_cursor(profile_id, store.ADZUNA_CURSOR_SORT_KEY)
    jobs, made, next_cursor, warnings = adzuna.run(app_id, app_key, prefs, cursor, min(ADZUNA_CALLS_PER_RUN, room), get)
    status.warnings += warnings
    if made:
        store.add_usage(profile_id, month, made)
    store.put_cursor(profile_id, next_cursor, store.ADZUNA_CURSOR_SORT_KEY)
    return jobs


def _scan(profile_id, status: ScanStatus, get, client, model_id, seconds_left, search_key, search_post, adzuna_keys) -> None:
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
    board_index: dict[str, list[ats.Job]] = {}  # every role on the boards you scan, by company, to match alert roles
    funnel = {"location": 0, "age": 0, "title": 0, "avoid": 0, "seen": 0}
    samples = {"location": Counter(), "title": Counter(), "avoid": Counter(), "age": Counter()}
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
                board_index.setdefault(alerts.norm_company(job.company), []).append(job)
                why = filtering.reject_reason(job, prefs)
                if why:
                    funnel[why] += 1
                    if why in samples:
                        label = job.location if why == "location" else job.title
                        if why == "age" and (days := filtering.age_days(job)) is not None:
                            label = f"{job.title} ({days:.0f} days old)"
                        samples[why][label[:90]] += 1
                elif job.key in seen:
                    funnel["seen"] += 1
                else:
                    candidates.append(job)
    status.funnel = funnel
    status.dropped = {k: [f"{name} ({n})" if n > 1 else name for name, n in c.most_common(SAMPLE_SIZE)] for k, c in samples.items()}
    if out_of_time:
        status.warnings.append("Ran out of time before reading every board.")

    for job in web_jobs:
        job.source = "web"
        if job.key not in seen and filtering.location_ok(job, prefs):
            candidates.append(job)

    # Roles from outside the boards you scan: job-alert emails, then Adzuna. Anything already on a board you scan,
    # already saved, or failing the free filters is dropped; the same role from two sources is kept once.
    known = {alerts.role_pair(p) for p in store.list_postings(profile_id)}
    pending = store.list_alert_jobs(profile_id)
    if pending:
        sorted_alerts = alerts.sort_alerts(pending, prefs, seen, board_index, known)
        candidates += sorted_alerts.candidates
        known |= {alerts.role_pair(j) for j in sorted_alerts.candidates}
        for key in sorted_alerts.done:
            store.delete_alert_job(profile_id, key)
        status.funnel.update(sorted_alerts.counts)
    from_adzuna = _adzuna(profile_id, prefs, status, get, adzuna_keys)
    if from_adzuna:
        sorted_adzuna = alerts.sort_jobs(from_adzuna, prefs, seen, board_index, known)
        candidates += sorted_adzuna.candidates
        status.funnel.update({"adzuna": len(from_adzuna), "adzuna_on_boards": sorted_adzuna.on_boards + sorted_adzuna.seen,
                              "adzuna_dropped": sorted_adzuna.dropped, "adzuna_new": sorted_adzuna.new})

    status.candidates = len(candidates)
    now = datetime.now(timezone.utc)

    points_for: dict[str, ranking.Points] = {}
    strong: list[Posting] = []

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
            points=points_for[job.key].total if job.key in points_for else 0,
            signals=points_for[job.key].notes if job.key in points_for else [],
        )
        store.put_posting(profile_id, posting)
        if job.ats == "alert":
            store.delete_alert_job(profile_id, job.key)  # handled: it is a saved role now
        return posting

    # Step 0: how open is each role to new graduates? Phrases and years first, a cheap model for the unclear ones, saved per
    # role. The label becomes points in the ranking below; it never removes a role.
    if prefs.levelCheck and candidates:
        first_look = ranking.by_points([(j, ranking.base_points(j, prefs, now)) for j in candidates], now)
        counts, level_warnings = level.annotate(
            profile_id, [j for j, _ in first_look], prefs, client=client or _bedrock(),
            model_id=os.environ.get("CLASSIFIER_MODEL_ID") or model_id, get=get, seconds_left=seconds_left,
            safety_seconds=SAFETY_SECONDS,
        )
        status.funnel.update(counts)
        status.funnel["level_open"] = sum(1 for j in candidates if j.level == "open")
        status.funnel["level_closed"] = sum(1 for j in candidates if j.level == "closed")
        status.warnings += level_warnings

    # Step 1, free: rank by what is known without a description (title, age, source, level) and keep the best pool.
    ranked = ranking.by_points([(j, ranking.base_points(j, prefs, now)) for j in candidates], now)
    pool = ranking.split_quota(ranked, MAX_SCORED_PER_RUN * POOL_MULTIPLIER, prefs.perCompany * POOL_MULTIPLIER, prefs.boardShare,
                               prefs.alertShare)

    # Step 2, free: read each description, drop what is clearly wrong, then add points for skills.
    def read(item):
        job, base = item
        if seconds_left() < SAFETY_SECONDS:
            return job, base, "out of time"
        try:
            ats.load_description(job, get)
            return job, base, None
        except Exception as error:  # one unreadable posting must not stop the others
            return job, base, f"{type(error).__name__}: {error}"

    survivors: list[tuple[ats.Job, ranking.Points]] = []
    max_years = prefs.maxYearsExperience
    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as fetch_pool:
        for job, base, problem in fetch_pool.map(read, pool):
            if problem:
                if problem != "out of time":
                    status.warnings.append(f"Could not read {job.company}: {job.title} ({problem[:120]})")
                continue
            hit = ranking.avoid_hit(job, prefs)
            needed = filtering.required_years(job.description) if max_years is not None else 0
            if hit or (max_years is not None and needed > max_years):
                reason = f'Skipped: mentions "{hit}".' if hit else f"Skipped: asks for {needed}+ years of experience."
                save(job, score=0, summary=reason, dismissed=True)
                status.skipped += 1
                continue
            survivors.append((job, ranking.full_points(job, prefs, now)))

    queue = ranking.split_quota(ranking.by_points(survivors, now), MAX_SCORED_PER_RUN, prefs.perCompany,
                               prefs.boardShare, prefs.alertShare)
    points_for = {job.key: pts for job, pts in queue}
    for group in ranking.GROUPS:
        status.funnel[f"queue_{group}"] = sum(1 for job, _ in queue if ranking.group_of(job) == group)
    status.funnel["queue_companies"] = len({ranking.company_of(job) for job, _ in queue})
    waiting = len(candidates) - len(pool) + len(survivors) - len(queue)

    client = client or _bedrock()

    def work(job: ats.Job):
        """Returns (job, kind, payload, usage): scored or failed. Failed calls can still have cost tokens."""
        if seconds_left() < SAFETY_SECONDS:
            return job, "failed", "out of time", {}
        try:
            scored = scoring.score_job(client, model_id, job, prefs, facts)
            return job, "scored", scored, scored.usage
        except scoring.ModelCallError as error:
            return job, "failed", f"{type(error).__name__}: {error}", error.usage
        except Exception as error:  # one bad posting must not sink the scan
            return job, "failed", f"{type(error).__name__}: {error}", {}

    errors: dict[str, int] = {}
    calls = failures = consecutive_failures = 0
    position = 0
    budget_hit = False
    items = [job for job, _ in queue]

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        while position < len(items) and calls < MAX_SCORED_PER_RUN and consecutive_failures < STOP_AFTER_FAILURES:
            size = min(BATCH, MAX_SCORED_PER_RUN - calls)
            left_micros = spend.remaining_micros(profile_id)
            if left_micros is not None:
                average = status.spentMicros // calls if calls and status.spentMicros else DEFAULT_CALL_MICROS
                size = min(size, left_micros // max(average, 1))
                if size <= 0:
                    budget_hit = True
                    break
            batch = items[position : position + size]
            position += len(batch)
            for job, kind, payload, usage in pool.map(work, batch):
                status.spentMicros += spend.record(profile_id, usage)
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

    left = waiting + len(items) - position
    if budget_hit:
        limit = spend.budget_micros() / spend.MICROS
        status.warnings.append(
            f"Stopped: this month's model budget of ${limit:.2f} is used up. {left} roles wait until next month, or raise modelMonthlyBudgetUsd."
        )
    elif left > 0:
        status.warnings.append(f"{left} more matching roles were not scored this scan; the best ones went first, the rest wait.")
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
